"""Generic battery: normalized mode and power helpers can trigger HA automations.

Only the state of charge and the power are needed: the power as one signed sensor (``battery_power``)
or as two sensors for charging and discharging. Without the mode selection and both power limits the
battery is measured and planned by EOS but never controlled (no charge or discharge limit feature);
the same holds while the mode mapping names no option for the normal mode or for the limits.
"""
from math import floor

from ..sdk import (
    BatteryDriver, BatteryFeatures, BatteryReading, Measurement, PluginField, PluginInfo,
    PluginParameterError, UnsupportedFeature, confirmed_state, entity_reading, number, parameters,
    plugin_operation, report_time,
)

MODES = ("auto","limits","block_discharge","grid_charge","grid_discharge")
CONTROLS = ("mode","charge_limit","discharge_limit")


class GenericBattery(BatteryDriver):
    info = PluginInfo("generic","Generic Home Assistant battery/inverter","battery")
    configuration = (
        PluginField("soc","Battery SoC",domains=("sensor",)),
        PluginField("soc_scale","SoC unit","choice",default="percent",choices=("percent","factor")),
        PluginField("battery_power","Signed battery power (optional)",required=False,default="",domains=("sensor",)),
        PluginField("battery_power_sign","Sign of the battery power","choice",default="charging_positive",
                    choices=("charging_positive","discharging_positive")),
        PluginField("charge_power","Charging power",required=False,default="",domains=("sensor",)),
        PluginField("discharge_power","Discharging power",required=False,default="",domains=("sensor",)),
        PluginField("mode","Control mode",required=False,default="",domains=("select","input_select")),
        PluginField("charge_limit","Charge power limit",required=False,default="",domains=("number","input_number")),
        PluginField("discharge_limit","Discharge power limit",required=False,default="",domains=("number","input_number")),
        PluginField('solar','PV power (optional)',required=False,default='',domains=('sensor',)),
        PluginField('inverter_ac','Signed inverter AC power (optional)',required=False,default='',domains=('sensor',)),
        PluginField('grid','Signed grid power (optional)',required=False,default='',domains=('sensor',)),
        PluginField("grid_charge_supported","Supports forced grid charging","boolean",default=True),
        PluginField("grid_discharge_supported","Supports forced grid export","boolean",default=False),
        PluginField("mode_map","Mode mapping","json",default={"auto":"auto","limits":"limits","block_discharge":"block_discharge","grid_charge":"grid_charge","grid_discharge":"grid_discharge"}),
    )

    def __init__(self,ha,params):
        values = parameters(self.configuration,params)
        self.ha = ha
        self.signed = bool(values["battery_power"])
        # Without any power sensor only the state of charge is read: enough for EOS to plan, the power is unknown.
        self.powered = self.signed or bool(values["charge_power"] or values["discharge_power"])
        if self.powered and not self.signed:
            for key in ("charge_power","discharge_power"):
                # One signed sensor or both directions: half a pair says nothing about the other half.
                if not values[key]: raise PluginParameterError("Both directions of the battery power are required",key)
        self.sign = -1 if values["battery_power_sign"]=="discharging_positive" else 1
        self.ids = {key:values[key] or "" for key in ("soc","mode","discharge_limit")}
        # A signed sensor is read for both directions; it is not two independent measurements.
        self.ids.update(charge_power="" if self.signed else values["charge_power"],
                        discharge_power="" if self.signed else values["discharge_power"],
                        battery_power=values["battery_power"] or "")
        self.ids.update(pv_limit=values["charge_limit"] or "",grid_charge=values["charge_limit"] or "",grid_discharge=values["discharge_limit"] or "")
        self.ids.update({key:values[key] for key in ('solar','inverter_ac','grid') if values[key]})
        own = BatteryDriver.measurement_keys if self.powered else tuple(
            key for key in BatteryDriver.measurement_keys if key not in ('battery_charge','battery_discharge'))
        self.measurement_keys=own+tuple(key for key in ('solar','inverter_ac','grid') if values[key])
        self.soc_scale = values["soc_scale"]
        modes = values["mode_map"]
        if modes.keys()-set(MODES) or any(not isinstance(value,str) or len(value)>80 or any(ord(c)<32 for c in value) for value in modes.values()):
            raise PluginParameterError("Invalid battery mode mapping",'mode_map')
        # A mode without an option is not used; blocking the discharge works through the limits as well.
        self.modes = {mode:modes.get(mode,"") for mode in MODES}
        self.modes["block_discharge"] = self.modes["block_discharge"] or self.modes["limits"]
        # Measured only: no control entities, or no option to hand the battery back and to set limits.
        self.controlled = all(values[key] for key in CONTROLS) and bool(self.modes["auto"] and self.modes["limits"])
        self.features = BatteryFeatures(charge_limit=self.controlled,discharge_limit=self.controlled,
            grid_charge=self.controlled and values["grid_charge_supported"] and bool(self.modes["grid_charge"]),
            grid_discharge=self.controlled and values["grid_discharge_supported"] and bool(self.modes["grid_discharge"]))

    def _read(self,states,now):
        self._source_problems={}
        soc = entity_reading(self,states,now,'soc','soc',120,('battery_soc',),
            {None,'1'} if self.soc_scale=='factor' else {None,'%'})
        if soc is not None and self.soc_scale=="factor": soc *= 100
        if self.signed:
            power = entity_reading(self,states,now,'battery_power','power',120,('battery_charge','battery_discharge'))
            sample = report_time(states,self.ids["battery_power"])
            charge = max(0,power*self.sign) if power is not None else None
            discharge = max(0,-power*self.sign) if power is not None else None
            samples = (sample,sample)
        elif not self.powered:
            charge = discharge = None
            samples = (None,None)
        else:
            charge = entity_reading(self,states,now,'charge_power','power',120,('battery_charge',))
            discharge = entity_reading(self,states,now,'discharge_power','power',120,('battery_discharge',))
            samples = (report_time(states,self.ids["charge_power"]),report_time(states,self.ids["discharge_power"]))
        return BatteryReading(soc,charge,discharge,report_time(states,self.ids["soc"]),*samples,
                              {key:Measurement(entity_reading(self,states,now,key,'power',45,(key,)),report_time(states,self.ids[key]))
                               for key in ('solar','inverter_ac','grid') if key in self.ids})

    @plugin_operation('power_limits')
    def power_limits(self,states):
        if not self.controlled: return None
        result=[]
        for key in ('pv_limit','discharge_limit'):
            self._operation_context={'stage':'control_bounds','parameter':'charge_limit' if key=='pv_limit' else key}
            attrs=self.ha.state(self.ids[key]).get('attributes',{})
            scale={'W':1,'kW':1000}.get(attrs.get('unit_of_measurement'))
            maximum=number(attrs.get('max'))
            if scale is None or maximum is None or not 0<maximum*scale<=1000000:
                raise ValueError('Battery hardware power limit unavailable')
            result.append(maximum*scale)
        return tuple(result)

    def _mode(self,mode):
        self._operation_context={'stage':'mode_option','parameter':'mode_map'}
        entity = self.ids["mode"]
        desired = self.modes[mode]
        row = self.ha.state(entity)
        if desired not in row.get("attributes",{}).get("options",[]):
            raise ValueError("Configured battery mode is not an available option")
        if row.get("state") != desired:
            self._operation_context={'stage':'write_confirmation','parameter':'mode'}
            self.ha.set(entity,desired)
            confirmed_state(self.ha,entity,lambda value:value.get("state")==desired)

    def _power(self,entity,watts):
        self._operation_context={'stage':'control_bounds','parameter':'charge_limit' if entity==self.ids['pv_limit'] else 'discharge_limit'}
        row = self.ha.state(entity)
        attrs = row.get("attributes",{})
        scale = {"W":1,"kW":1000}.get(attrs.get("unit_of_measurement"))
        maximum,minimum,step = number(attrs.get("max")),number(attrs.get("min")),number(attrs.get("step"))
        if scale is None or minimum is None or maximum is None or step is None or minimum>0 or maximum<=0 or step<=0:
            raise ValueError("Battery power entity requires W/kW, min<=0, max>0 and step>0")
        target = floor(min(maximum,watts/scale)/step+1e-9)*step
        if number(row.get("state")) is None:
            raise ValueError("Battery power limit unavailable")
        if abs(float(row["state"])-target)>=step/2:
            self._operation_context['stage']='write_confirmation'
            self.ha.set(entity,target)
            confirmed_state(self.ha,entity,lambda value:number(value.get("state")) is not None and abs(float(value["state"])-target)<step/2)

    @plugin_operation('apply')
    def _apply(self,command,states):
        if not self.controlled: raise UnsupportedFeature("battery control")
        charge = command.charge_w if command.mode!="grid_discharge" else 0
        discharge = command.discharge_w if command.mode not in {"block_discharge","grid_charge"} else 0
        self._power(self.ids["pv_limit"],charge)
        self._power(self.ids["discharge_limit"],discharge)
        self._mode(command.mode)

    @plugin_operation('release')
    def _release(self,states):
        # A battery that is only measured was never changed: there is nothing to hand back.
        if self.controlled: self._mode("auto")

PLUGINS = (GenericBattery,)
