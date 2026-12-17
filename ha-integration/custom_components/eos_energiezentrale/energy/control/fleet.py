"""Multiple independently planned vehicles sharing one metered grid connection."""
from copy import deepcopy
from dataclasses import replace
import json
import re

from ..sdk.states import reading
from .controller import SHARED_BATTERY_SETTINGS, Controller
from ..eos.measurements import device_samples
from ..measurements.consumption import ConsumptionBalance, apply_balance, split_vehicles
from ..sdk.contracts import BatteryCommand
from ..model.domain import battery_command, house_only, within_import_limit
from ..sdk.values import instant
from .drivers import WALLBOX_DRIVERS
from .settings import Configuration, changed_settings, daily_settings, save
from ..adapters.history import History
from ..vehicles.projection import average_power
from ..views.display import DisplayValues
from .alignment import ChargeTransitionDisplay, report_times
from ..vehicles.limits import optional_charger
from ..sdk.power_supply import configured_supply, requires_pause, supply_view
from ..vehicles.assignment import DEFAULT_WINDOW_S, Assignments, car_profile, load_assignments


def vehicle_options(options, *, include_vehicles=False):
    """Validated vehicle rows: by default only those with a wallbox (charging points).

    A row with ``wallbox_type`` "none" is a vehicle without its own wallbox; it can be
    assigned to any wallbox. ``include_vehicles`` returns those rows as well."""
    raw=options.get("vehicles", "[]")
    rows=json.loads(raw) if isinstance(raw,str) else raw
    if not isinstance(rows,list) or len(rows)>8:
        raise ValueError("Up to eight vehicles are supported")
    result=[]
    resources={options["battery_resource"]}
    identities=set()
    controls=set()
    devices=set()
    allowed={"id","name","resource","soc_entity","soc_scale","range_entity","capacity_wh",
             "charging_efficiency","max_current_a","max_phases","wallbox_type","wallbox_parameters",
             "connected_entity"}
    vehicles_only=[]
    for row in rows:
        if not isinstance(row,dict) or row.keys()-allowed:
            raise ValueError("Invalid vehicle definition")
        identity=row.get("id")
        if not isinstance(identity,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}",identity) or identity in identities:
            raise ValueError("Vehicle IDs must be unique")
        identities.add(identity)
        values={**options,"vehicles":"[]","vehicle_name":row.get("name","E-Auto"),
                "vehicle_resource":row.get("resource",identity),"car_soc_entity":row.get("soc_entity",""),
                "car_soc_scale":row.get("soc_scale","factor"),
                # A single listed vehicle may use the range sensor from the source sensors.
                "car_range_entity":row.get("range_entity") or (options.get("car_range_entity","") if len(rows)==1 else ""),
                "wallbox_type":row.get("wallbox_type","nrgkick"),
                "wallbox_parameters":json.dumps(row.get("wallbox_parameters",{})),
                "car_connected_entity":row.get("connected_entity","")}
        for key in ("capacity_wh","charging_efficiency","max_current_a","max_phases"):
            if key in row:
                values[key]=row[key]
        connected=values["car_connected_entity"]
        if not isinstance(connected,str) or connected and not re.fullmatch(r"(binary_sensor|sensor|input_boolean)\.[a-z0-9_]+",connected):
            raise ValueError("Invalid vehicle connection sensor")
        if values["wallbox_type"] == "none":
            # A vehicle without its own wallbox charges at the wallbox it is assigned to.
            vehicles_only.append((identity,{**values,"vehicle_resource":""}))
            continue
        if values["vehicle_resource"] in resources:
            raise ValueError("Each vehicle needs its own EOS resource")
        resources.add(values["vehicle_resource"])
        if values["wallbox_type"] == "none" or values["wallbox_type"] not in WALLBOX_DRIVERS:
            raise ValueError("Each vehicle needs a supported wallbox")
        driver=WALLBOX_DRIVERS[values["wallbox_type"]](None,json.loads(values["wallbox_parameters"]))
        ids={driver.ids[key] for key in ("enable","current","phases","power") if driver.ids[key]}
        if ids & controls:
            raise ValueError("Wallbox control entities cannot be shared by vehicles")
        controls.update(ids)
        device_key=getattr(driver,"device_key",None)
        if device_key:
            if device_key in devices:
                raise ValueError("Direct wallboxes cannot be shared by vehicles")
            devices.add(device_key)
        result.append((identity,values))
    if vehicles_only and not result:
        raise ValueError("At least one vehicle needs a wallbox")
    if include_vehicles:
        order={row["id"]:index for index,row in enumerate(rows)}
        return sorted(result+vehicles_only,key=lambda item:order[item[0]])
    return result


def reserved_grid(grid, actual, targets, current):
    """Reserve unobserved increases; never spend unconfirmed reductions."""
    return grid+sum(max(0,watts-actual.get(key,0)) for key,watts in targets.items() if key!=current)


class MeteredAdapter:
    def __init__(self,ha,options,identity,targets):
        self.ha,self.options,self.identity,self.targets=ha,options,identity,targets
        self.rows=None
        self.commanded={}
        driver=WALLBOX_DRIVERS[options["wallbox_type"]](None,json.loads(options["wallbox_parameters"]))
        self.ids=driver.ids
        # A charger with a fixed current has no entities for current and phases. Only a plugin
        # that names its current and phases has a known power; others are reserved as before.
        amps,phases=getattr(driver,"amps",None),getattr(driver,"phase_count",None)
        self.fixed_w=(amps*phases*230 if getattr(driver.features,"fixed_current",False) is True
                      and isinstance(amps,(int,float)) and isinstance(phases,(int,float)) else None)
    def states(self):
        return deepcopy(self.rows) if self.rows is not None else self.ha.states()
    def state(self,entity):
        return self.ha.state(entity)
    def set(self,entity,value):
        if entity not in {self.ids["enable"],self.ids["current"],self.ids["phases"]}:
            self.ha.set(entity,value)
            return
        # An increase is reserved before the command, so nothing is switched on unreserved.
        commanded={**self.commanded,entity:value}
        target=self.setpoint(commanded)
        self.targets[self.identity]=max(target,self.targets.get(self.identity,0))
        self.ha.set(entity,value)
        self.commanded=commanded
        self.targets[self.identity]=target
    def setpoint(self,commanded):
        """Power [W] the commanded wallbox state may draw; reserved for the other vehicles."""
        if not commanded.get(self.ids["enable"],self.ha.state(self.ids["enable"]).get("state")=="on"):
            return 0
        if self.fixed_w is not None:
            return self.fixed_w
        try:
            amps=float(commanded.get(self.ids["current"],self.ha.state(self.ids["current"]).get("state")))
            phases=float(commanded.get(self.ids["phases"],self.ha.state(self.ids["phases"]).get("state")))
            return amps*phases*230
        except (KeyError,ValueError,TypeError):
            raise ValueError("Wallbox setpoint cannot be reserved") from None
    def publish_soc(self,*args):
        pass


class MeterOnlyBattery:
    # Reads the fleet's battery for one vehicle controller; the fleet owns and reports it.
    meter_only=True
    def __init__(self,driver):
        self.driver,self.ids=driver,driver.ids
    def read(self,*args):
        return self.driver.read(*args)
    @property
    def measurement_keys(self):
        return self.driver.measurement_keys
    @property
    def info(self):
        return self.driver.info
    def apply(self,*args):
        pass
    def release(self,*args):
        pass


def create_controller(ha,options,directory):
    vehicles=vehicle_options(options)
    if not vehicles:
        return Controller(ha,Configuration(options,ha,directory))
    return FleetController(ha,options,directory,vehicles,vehicle_options(options,include_vehicles=True))


class FleetController(Controller):
    def __init__(self,ha,options,directory,vehicles,cars=None):
        self.real_ha,self.targets,self.controllers=ha,{},[]
        self.vehicle_snapshots=[]
        self.global_options=options
        self.primary_history=None
        self.fleet_display_values=DisplayValues(options.get("display_hold_s",900))
        self.fleet_consumption=ConsumptionBalance()
        self.fleet_alignment=ChargeTransitionDisplay(options.get("display_hold_s",900),options.get("display_transition_s",30))
        for index,(identity,values) in enumerate(vehicles):
            child_dir=directory if index==0 else directory/"vehicles"/identity
            child_dir.mkdir(parents=True,exist_ok=True)
            proxy=MeteredAdapter(ha,values,identity,self.targets)
            config=Configuration(values,proxy,child_dir)
            config.wallbox.diagnostic_scope = f'vehicle/{index+1}/wallbox'
            if index==0:
                self.battery_driver=config.battery
                config.battery=MeterOnlyBattery(self.battery_driver)
                super().__init__(proxy,config)
                controller=self
                vehicle_dir=directory/"vehicles"/identity
                vehicle_dir.mkdir(parents=True,exist_ok=True)
                self.primary_history=History(vehicle_dir/"history.sqlite3")
                self.primary_settings_path=vehicle_dir/"daily.json"
                if self.primary_settings_path.exists():
                    saved=json.loads(self.primary_settings_path.read_text(encoding="utf-8"))
                    shared_keys=SHARED_BATTERY_SETTINGS | {'_battery_limits_managed'}
                    config.daily=daily_settings({**config.daily,**{key:value for key,value in saved.items() if key not in shared_keys},"fast":False},values["regulation_interval_s"])
            else:
                config.battery=MeterOnlyBattery(self.battery_driver)
                controller=Controller(proxy,config)
                controller.update_eos=lambda now,clock,child=controller:self._share_plan(child)
            controller.support_driver = self.battery_driver
            # Vehicles move between wallboxes; each one keeps its learned range factor.
            controller.range_factors = self.range_factors
            # Children follow the fleet's remembered intent, including the
            # assumption that devices may still hold commands after a crash.
            controller.scope = dict(self.scope)
            controller.eos_prices = self.eos_prices
            controller.owned = self.armed
            self.controllers.append((identity,controller,proxy))
        self.fleet_resources={self.config.options["battery_resource"],*(app.config.options["vehicle_resource"] for _,app,_ in self.controllers)}
        self.share_assignment(directory,cars if cars is not None else vehicles)
        self.share_general_settings()

    def share_assignment(self,directory,cars):
        """One assignment of all vehicles to all wallboxes; the fleet observes it once per poll."""
        assignments=Assignments({identity:{"name":str(values.get("vehicle_name") or identity).strip(),
                                           "connected_entity":values.get("car_connected_entity","")}
                                 for identity,values in cars},
                                {identity:identity for identity,_,_ in self.controllers},
                                self.global_options.get("vehicle_match_window_s",DEFAULT_WINDOW_S),
                                load_assignments(directory/"assignment.json"))
        profiles={identity:car_profile(values) for identity,values in cars}
        entities={identity:values.get("car_connected_entity","") for identity,values in cars
                  if values.get("car_connected_entity")}
        for identity,app,_ in self.controllers:
            app.assignments=assignments
            app.assignment_path=directory/"assignment.json"
            app.assignment_point=identity
            app.assignment_owner=False
            app.car_profiles=profiles
            app.home_car=profiles[identity]
            app.assigned_car=identity
        self.assignment_entities=entities

    def assignment_controllers(self):
        return tuple(app for _,app,_ in self.controllers)

    def observe_assignment(self,boxes,rows,now):
        plugged={key:box.plugged if box.status not in ('unknown','unavailable','') else None
                 for key,box in boxes.items()}
        self.assignments.observe(now,plugged,self.assignment_sensors(rows))
        self.store_assignments()

    def close_resources(self):
        for _, app, _ in self.controllers:
            close = getattr(app.config.wallbox, 'close', None)
            if close is not None:
                close()

    def _share_plan(self,child):
        child.eos_run=self.eos_run
        child.plan=self.plan
        child.resource_plans=self.resource_plans
        child.eos_failure_since=self.eos_failure_since
        child.plan_failure_since=self.plan_failure_since
        child.forecast=[dict(row) for row in self.forecast]
        child.forecast_vehicle_resource=self.forecast_vehicle_resource
        child.eos_powers=self.eos_powers
        child.forecast_failure_since=self.forecast_failure_since
        child.forecast_failure=self.forecast_failure

    def persist_primary_settings(self):
        save(self.primary_settings_path,{**self.config.daily,"fast":False})

    def share_general_settings(self):
        for _, app, _ in self.controllers:
            app.config.daily.update({key: self.config.daily[key] for key in SHARED_BATTERY_SETTINGS})

    def change_vehicle_settings(self,identity,values):
        controller=next((app for key,app,_ in self.controllers if key==identity),None)
        if controller is None:
            raise ValueError("Unknown vehicle")
        # Battery bounds and support are one shared policy, not per-wallbox settings.
        shared={key:values[key] for key in SHARED_BATTERY_SETTINGS if key in values}
        specific={key:value for key,value in values.items() if key not in shared}
        shared_checked=daily_settings({**self.config.daily,**shared},self.config.options["regulation_interval_s"])
        merged=changed_settings(controller.config.daily,specific,controller.config.options["regulation_interval_s"])
        controller.config.update(merged)
        if controller is self:
            self.persist_primary_settings()
        if shared:
            self.config.update({**self.config.daily,**{key:shared_checked[key] for key in shared}},manage_battery_limits=bool(shared.keys() & {"battery_min_soc","battery_max_soc"}))

    def tick(self,now,clock):
        """One cycle of every vehicle, then their exchange with EOS that control does not wait for."""
        for _,app,_ in self.controllers:
            app.begin_cycle(now)
        try:
            self.fleet_tick(now,clock)
        finally:
            # The snapshot only holds for this cycle: a release afterwards needs current states.
            for _,_,proxy in self.controllers:
                proxy.rows=None
        for _,app,_ in self.controllers:
            app.send_measurements()

    def fleet_tick(self,now,clock):
        rows=self.real_ha.states()
        opts=self.config.options
        if any(app.backup_paused for _,app,_ in self.controllers):
            self.backup_paused=True
        from ..measurements.sources import resolve_sources
        supply=configured_supply(opts,rows,now)
        # Same latch order as Controller.tick: a configured status before reads.
        if opts.get('backup_mode_entity') and requires_pause(supply,now,opts,rows):
            self.backup_paused=True
        battery=self.read_control_input(self.battery_driver,rows,now,'battery_read')
        if not opts.get('backup_mode_entity'):
            supply=self.device_supply(battery.power_supply,now)
        if requires_pause(supply,now,opts,rows):
            self.backup_paused=True
        for _,app,_ in self.controllers:
            if self.backup_paused:
                app.backup_paused=True
        primary_box=self.read_control_input(self.config.wallbox,rows,now,'wallbox_read')
        shared_keys=("solar","grid","house_total","heat","price","heat_load")
        opts,rows,shared_sources=resolve_sources(opts,rows,
            ((self.battery_driver,battery),(self.config.wallbox,primary_box)),now,keys=shared_keys,eos_prices=self.eos_prices)
        grid=reading(rows,opts["grid_entity"],now,"power",45)
        boxes={key:app.read_control_input(app.config.wallbox,rows,now,'wallbox_read')
               for key,app,_ in self.controllers}
        actual={key:box.watts for key,box in boxes.items()}
        self.observe_assignment(boxes,rows,now)
        complete=all(value is not None for value in actual.values())
        # A wallbox may report a start before the grid meter does.
        sample=instant(shared_sources['sources'].get('grid',{}).get('sample'))
        metered={key:app.metered_car(boxes[key],sample) or 0 for key,app,_ in self.controllers}
        snapshots=[]
        for key,app,proxy in self.controllers:
            if app is not self:
                app.config.daily.update({name:self.config.daily[name] for name in SHARED_BATTERY_SETTINGS})
                app.appliance_reserve_w=self.appliance_reserve_w
                app.storage_power=self.storage_power
            box=app.read_control_input(app.config.wallbox,rows,now,'wallbox_read')
            if not box.plugged and box.watts == 0:
                self.targets[key]=0
            proxy.rows=deepcopy(rows)
            # The fresh common grid meter still bounds all physical load.
            # Unknown charger consumption earns no credit for a reduction.
            portable_only = all(actual[identity] is not None or optional_charger(child.config.wallbox)
                                for identity, child, _ in self.controllers)
            if grid is not None and (complete or portable_only):
                effective=reserved_grid(grid,metered,self.targets,key)
                proxy.rows[opts["grid_entity"]]={**rows[opts["grid_entity"]],"state":str(effective),
                    "attributes":{**rows[opts["grid_entity"]].get("attributes",{}),"unit_of_measurement":"W"}}
            elif not complete:
                # Retain an explicit unavailable row. Removing an internal
                # plugin row would let source resolution reinsert raw headroom.
                proxy.rows[opts["grid_entity"]]={"state":None,"attributes":{"unit_of_measurement":"W"}}
            if app is not self:
                app.scope=dict(self.scope)
                if self.restore_pending:
                    app.restore_pending=True
            try:
                app.control_tick(now,clock)
                if getattr(app.config.wallbox,"device_key",None) or proxy.fixed_w is not None:
                    target=app.commanded_car_w
                    if target is None and box.enabled and box.phases is not None and box.amps is not None:
                        target=box.phases*box.amps*(box.nominal_voltage or 230)
                    if target is not None:
                        self.targets[key]=max(0,target)
            finally:
                self.owned=any(child.owned for _,child,_ in self.controllers)
            pv_count=sum(child.config.daily['pv'] and not child.config.daily['fast']
                         and child.vehicle_connected is not False for _,child,_ in self.controllers)
            payload=Controller.snapshot(app,now,pv_share=1/max(1,pv_count))
            # Controller.snapshot binds the EV curve to this child's resource.
            vehicle_history=self.primary_history if app is self else app.history
            if app is self:
                vehicle_history.write(now,payload["live"])
            payload.update(id=key,name=app.config.options["vehicle_name"])
            snapshots.append(payload)
        self.vehicle_snapshots=snapshots
        self.live=dict(self.live)
        self.live["grid"]=grid
        self.live["car"]=sum(actual.values()) if complete else None
        self.live["car_soc"]=None
        self.live.update(car_range=None,car_range_source=None,car_range_per_soc=None)
        # The primary tick saw a reserved grid value; balance the fleet on the real meter.
        self.live["house_total"]=self.live.get("house_total_measured")
        commanded=[app.commanded_car_w for _,app,_ in self.controllers]
        balance=self.fleet_consumption.update(self.live,now,car_enabled=True,heat_enabled=bool(opts["heat_entity"]),
            commanded_car_w=sum(commanded) if self.armed and all(value is not None for value in commanded) else None,
            island=supply_view(self.power_supply,now)['state']=='backup')
        balance["consumers"].update({"car/"+identity:value for identity,value in
            split_vehicles(balance["consumers"]["car"],actual,self.targets).items()})
        apply_balance(self.live,balance,True,bool(opts["heat_entity"]))
        self.display.pop("car",None)
        self.display.pop("house",None)
        if complete:
            stamps=[instant(rows[proxy.ids["power"]]["last_reported"])
                    for _,_,proxy in self.controllers if rows.get(proxy.ids["power"],{}).get("last_reported")]
            self.fleet_display_values.remember("car",self.live["car"],min(stamp for stamp in stamps if stamp is not None) if any(stamps) else now,now)
        else:
            values=[(payload["live"].get("car"),payload["display"].get("car")) for payload in snapshots]
            if all(value is not None or retained is not None for value,retained in values):
                self.display["car"]={"value":sum(value if value is not None else retained["value"] for value,retained in values),
                                     "age_s":max((retained["age_s"] if value is None else 0 for value,retained in values)),"estimated":True}
            elif (retained:=self.fleet_display_values.retained("car",now)) is not None:
                self.display["car"]=retained
        if self.live["house"] is not None:
            sources=[opts["house_entity"]]+([opts["heat_entity"]] if opts["heat_entity"] else [])
            stamps=[instant(rows.get(entity,{}).get("last_reported") or rows.get(entity,{}).get("last_updated")) for entity in sources]
            if "car" in self.fleet_display_values.samples:
                stamps.append(self.fleet_display_values.samples["car"][1])
            self.fleet_display_values.remember("house",self.live["house"],min(stamp for stamp in stamps if stamp is not None) if any(stamps) else now,now)
        else:
            values={key:self.live.get(key) if self.live.get(key) is not None else self.display.get(key,{}).get("value")
                    for key in ("house_total","car","heat")}
            estimate=house_only(values["house_total"],values["car"],values["heat"] if opts["heat_entity"] else 0)
            if estimate is not None:
                self.display["house"]={"value":estimate,"age_s":max((self.display.get(key,{}).get("age_s",0) for key in values)),"estimated":True}
            elif (retained:=self.fleet_display_values.retained("house",now)) is not None:
                self.display["house"]=retained
        times=report_times(rows,opts,self.battery_driver.ids,{},now)
        if self.live['solar'] is None and (retained := self.pv_availability.retained(now)) is not None:
            self.display['solar'] = retained
        car_times=[instant(rows.get(proxy.ids["power"],{}).get("last_reported") or rows.get(proxy.ids["power"],{}).get("last_updated")) for _,_,proxy in self.controllers]
        times["car"]=min(car_times) if all(car_times) else None
        commands=[app.last_write for _,app,_ in self.controllers if app.last_write is not None]
        expected=sum(max(self.targets.get(identity,0),actual[identity] or 0) for identity,_,_ in self.controllers) if 'vehicle' in self.control_domains() else None
        self.flow_display=self.fleet_alignment.update(self.live,times,now,True,bool(opts["heat_entity"]),self.display,
            expected_car_w=expected,command_at=max(commands) if commands else None)
        for payload in snapshots:
            payload["live"]={**payload["live"],"grid":grid,"house":self.live["house"],"house_total":self.live["house_total"],
                             "house_total_measured":self.live["house_total_measured"],"balance":self.live["balance"]}
        # Diagnostics describe the actual shared meter, rather than temporary
        # headroom suppression when a charger measurement is missing.
        for report in [self.source_configuration]+[payload['source_configuration'] for payload in snapshots]:
            report['sources'].update(shared_sources['sources'])
            for status in ('missing','unavailable'):
                report[status]=sorted((set(report[status])-set(shared_keys))|set(shared_sources[status]))
        self.history.write(now,self.live)
        if ('battery' not in self.control_domains() or any(app.backup_paused for _,app,_ in self.controllers)
                or not any(app.owned for _,app,_ in self.controllers)):
            self.grid_charge_refused(None)
            return
        self.control_step="battery_control"
        battery=self.read_control_input(self.battery_driver,rows,now,'battery_read')
        if 'battery_read' in self.read_hold:
            # A held storage reading keeps the last confirmed storage command, within the import limit.
            if self.held_charge_unsafe(grid):
                self.battery_call(self.battery_driver.apply,self.battery_dispatch(BatteryCommand('limits'),self.live),rows,grid=grid)
            return
        order=self.order_for(opts["battery_resource"],now)
        pending=sum(app.vehicle_increase(boxes[key],now) for key,app,_ in self.controllers)
        command=battery_command(order,battery.soc,{**opts,**self.planned_powers(),"import_reserve_w":self.import_reserve(pending),"battery_min_soc":self.config.daily["battery_min_soc"],
            "battery_max_soc":self.config.daily["battery_max_soc"]},self.config.daily["battery_pv_support"] and
            any(app.pv_session and app.read_control_input(app.config.wallbox,rows,now,'wallbox_read').charging
                for _,app,_ in self.controllers),
            grid,*self.metered_storage(battery.discharge,battery.charge,grid))
        if grid is None or not (complete or portable_only):
            # Without a usable common grid reading nothing is charged from the grid.
            command=within_import_limit(command,0,None,None,None)
        else:
            command=self.limit_import(command,grid,battery.discharge,battery.charge,pending,now)
        if any(app.pv_support.active for _,app,_ in self.controllers):
            command=BatteryCommand('limits',0,opts['battery_discharge_w'])
        if command is None:
            self.battery_call(self.battery_driver.release,rows,grid=grid)
            self.grid_charge_refused(None)
        else:
            minimum=max((app.config.daily['battery_pv_min_soc'] for _,app,_ in self.controllers
                         if app.pv_support.active),default=self.config.daily['battery_min_soc'])
            command=self.battery_dispatch(command,self.live,max(self.config.daily['battery_min_soc'],minimum))
            required=max((app.pv_support.required_w for _,app,_ in self.controllers if app.pv_support.active),default=0)
            if command.net_demand_w is not None and required:
                command=replace(command,required_discharge_w=required)
            self.battery_call(self.apply_battery,self.battery_driver,command,rows,grid=grid)

    def release_battery(self,states):
        self.battery_driver.release(states)
        self.storage_power.confirmed(None,self.release_time())

    def pause_vehicles(self,states,now):
        errors=[]
        for key,app,_ in self.controllers:
            app.pv_support.reset()
            try:
                app.config.wallbox.pause(app.config.wallbox.read(states,now))
            except Exception as error:
                errors.append(error)
            else:
                app.holding.discard('vehicle')
            app.pv_session=False
            app.commanded_car_w=None
            app.phase_target=app.candidate=None
            self.targets[key]=0
        if errors:
            raise errors[0]

    def release_until_ready(self,states,now,*,pause_wallbox=True):
        """While another vehicle already regulates its wallbox and the shared
        battery, a waiting primary vehicle releases only its own wallbox."""
        if not any(app.owned for _,app,_ in self.controllers if app is not self):
            return Controller.release_until_ready(self,states,now,pause_wallbox=pause_wallbox)
        if not pause_wallbox or 'vehicle' not in self.holding|self.control_domains():
            return
        self.control_step='restore_release'
        self.targets[self.controllers[0][0]]=0
        try:
            # Only the primary wallbox; MeterOnlyBattery: no battery command.
            self.pv_support.reset()
            self.config.wallbox.pause(self.config.wallbox.read(states,now))
            self.owned=False
            self.pv_session=False
            self.phase_target=self.candidate=None
        except (OSError,ValueError) as error:
            self.record_failure('release',error)
        else:
            self.errors.pop('release',None)

    def release(self,states,now,*,pause_wallbox=True):
        errors=[]
        held=set().union(*(app.holding for _,app,_ in self.controllers))|self.control_domains()
        for key,app,_ in self.controllers:
            app.pv_support.reset()
            try:
                if pause_wallbox and 'vehicle' in held:
                    app.config.wallbox.pause(app.config.wallbox.read(states,now))
            except Exception as error:
                errors.append(error)
            else:
                # Nothing is commanded any more; a later tick must not reserve it again.
                app.commanded_car_w=None
            app.pv_session=False
            app.phase_target=app.candidate=None
            self.targets[key]=0
        try:
            if 'battery' in held:
                self.release_battery(states)
        except Exception as error:
            errors.append(error)
        if errors:
            raise errors[0]
        for _,app,_ in self.controllers:
            app.owned=False

    def vehicle_histories(self,now):
        keys={"time","car","car_soc","car_actual_mode","car_mode","car_status","solar","price"}
        return {identity:[{key:value for key,value in row.items() if key in keys}
                          for row in (self.primary_history if app is self else app.history).read(now)]
                for identity,app,_ in self.controllers}

    def eos_measurement_samples(self,battery,box):
        """The fleet owns the shared battery: it reports its SoC and power once, with the first vehicle.

        Every vehicle controller, including the first, only reads the battery (MeterOnlyBattery).
        """
        storage=[] if self.storage_absent() else device_samples(self.config.options.get('battery_resource'),soc=battery.soc,
                              charge_w=battery.charge,discharge_w=battery.discharge)
        return storage+super().eos_measurement_samples(battery,box)

    def snapshot(self,now):
        from .charge_plans import plan_view
        result=Controller.snapshot(self,now)
        result['control_paused']=any(app.backup_paused for _,app,_ in self.controllers)
        controllers={identity:app for identity,app,_ in self.controllers}
        result["vehicles"]=[{**payload,"vehicle_planning":controllers[payload["id"]].vehicle_planning_state(now),
                             "source_configuration":self.pv_availability.decorate(deepcopy(payload['source_configuration']),now),
                             "charge_plan_view":plan_view(controllers[payload['id']].config.daily,now,self.config.zone),
                             "charge_target_soc":controllers[payload['id']].goal_target(now),
                             "charge_goal_active":controllers[payload['id']].goal_active(now),
                             "eos_run":controllers[payload['id']].eos_run_state(now),
                             "errors":controllers[payload["id"]].visible_errors(now),
                             "error_details":dict(controllers[payload["id"]].error_details),
                             "settings":dict(controllers[payload["id"]].config.daily)}
                            for payload in self.vehicle_snapshots]
        result['live']['car_connected']=any(vehicle['live'].get('car_connected') is not False for vehicle in self.vehicle_snapshots)
        result['live']['car_available']=any(vehicle['live'].get('car_available') for vehicle in self.vehicle_snapshots)
        references=[vehicle.get("power_reference",{}).get("car") for vehicle in self.vehicle_snapshots]
        result["power_reference"]["car"]=sum(references) if references and all(value is not None for value in references) else None
        result["vehicle_name"]="E-Autos"
        # Total charging power: the sum of every vehicle's forecast, only where all of them are known.
        vehicle_rows=[payload.get("forecast") or [] for payload in self.vehicle_snapshots]
        def total(row):
            start,end=instant(row.get("time")),instant(row.get("end"))
            if start is None or end is None or end<=now or not vehicle_rows:
                return None
            values=[average_power(rows,max(start,now),end) for rows in vehicle_rows]
            return sum(values) if all(value is not None for value in values) else None
        # Rows that only carried the primary vehicle's local estimate are dropped.
        rows=[{k:v for k,v in row.items() if k not in {"car","car_soc"}} for row in result["forecast"]]
        result["forecast"]=[{**row,**({"car":power} if (power:=total(row)) is not None else {})}
                            for row in rows if set(row)-{"time","end"}]
        return result
