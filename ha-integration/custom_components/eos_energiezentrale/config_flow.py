"""Guided setup and separate commissioning options."""
from functools import partial
import json
import probatio as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import DEFAULTS, DOMAIN, GROUPS, LANGUAGES
from .energy.adapters.eos_api import EOS_TIMEOUT_S, eos_timeout
from .energy.sdk.http import request
from .flow.validation import validate_options
from .flow.config_logging import configuration_failure, configuration_success
from .flow.plugin_forms import (
    PluginFormMixin, plugin_choices, async_plugin_object, configured, plugin_configuration_error,
)
from .energy.control.drivers import BATTERY_DRIVERS, WALLBOX_DRIVERS
from .energy.sdk.measurements import SENSOR_OPTIONS
from .flow.device_forms import DeviceFormMixin
from .flow.menus import show_menu


class OptionalWeatherSelector(selector.EntitySelector):
    """Keep the native weather picker while accepting a cleared optional selection."""

    def __call__(self, value):
        return "" if value == "" else super().__call__(value)


def schema_for(group, values):
    fields = {}
    for key in GROUPS[group]:
        default = values[key]
        if group == 'connection' and key == 'vehicle_resource':
            # Only vehicles with their own wallbox have an EOS resource.
            vehicles=[row for row in json.loads(values.get('vehicles','[]')) if row.get('wallbox_type')!='none']
            if vehicles:
                resources={row['id']:row.get('resource',row['id']) for row in vehicles}
                control=selector.ObjectSelector(selector.ObjectSelectorConfig(fields={
                    row['id']:{'label':f"{row.get('name',row['id'])} ({row['id']})",'required':True,
                               'default':resources[row['id']],'selector':selector.TextSelector()}
                    for row in vehicles}))
                fields[vol.Required('vehicle_resources',default=values.get('vehicle_resources',resources))]=control
                continue
        if key.endswith("_entity"):
            field = (OptionalWeatherSelector(selector.EntitySelectorConfig(domain="weather"))
                     if key == 'weather_entity' else OptionalWeatherSelector(selector.EntitySelectorConfig(domain=['binary_sensor','sensor']))
                     if key == 'backup_mode_entity' else OptionalWeatherSelector(selector.EntitySelectorConfig(domain="sensor")))
        elif isinstance(default, bool):
            field = selector.BooleanSelector()
        elif key in {"language", "car_soc_scale", "heat_load_scale", "battery_type", "wallbox_type"}:
            choices = {"language": list(LANGUAGES), "car_soc_scale": ["factor", "percent"], "heat_load_scale": ["percent","factor"],
                       "battery_type": plugin_choices(BATTERY_DRIVERS), "wallbox_type": plugin_choices(WALLBOX_DRIVERS)}[key]
            field = selector.SelectSelector(selector.SelectSelectorConfig(options=choices))
        elif isinstance(default, (int, float)):
            field = vol.Coerce(type(default))
        else:
            field = selector.TextSelector(selector.TextSelectorConfig(
                type=selector.TextSelectorType.PASSWORD if key == "influx_password"
                else selector.TextSelectorType.TEXT, multiline=key.endswith("_parameters") or key == "vehicles"))
        optional_source = key in SENSOR_OPTIONS or key in ('weather_entity', 'backup_mode_entity')
        marker = vol.Optional if optional_source or key in {"influx_url", "influx_user", "influx_password", "influx_password_env"} else vol.Required
        # Password fields must not send the saved credential back as a form default.
        omit_default = key == "influx_password" or (optional_source and not default)
        if key in SENSOR_OPTIONS or key == 'backup_mode_entity' or key=='vehicle_resource' and values.get('wallbox_type')=='none':
            # Suggested values remain visible, but clearing an optional picker
            # must not reinsert the old entity through schema defaults.
            fields[vol.Optional(key, description={"suggested_value": default} if default else {})] = field
        else:
            fields[marker(key, **({} if omit_default else {"default": default}))] = field
    return vol.Schema(fields)


def connection_values(base, submitted):
    """Keep vehicle EOS assignments in the existing device list only."""
    values={**base,**submitted}
    values.pop('vehicle_resources',None)
    if base.get('wallbox_type')=='none' and not json.loads(base.get('vehicles','[]')):
        values['vehicle_resource']=submitted.get('vehicle_resource','')
    if 'vehicle_resources' in submitted:
        rows=json.loads(base.get('vehicles','[]'))
        charging=[row for row in rows if row.get('wallbox_type')!='none']
        resources=submitted['vehicle_resources']
        if (not charging or not isinstance(resources,dict)
                or resources.keys()!={row['id'] for row in charging}
                or any(not isinstance(value,str) for value in resources.values())):
            raise ValueError('Invalid vehicle resource assignment')
        values['vehicles']=json.dumps([{**row,'resource':resources[row['id']]} if row['id'] in resources else row
                                       for row in rows])
    return values


async def check(hass, values, connection=False, stage='validation'):
    try:
        validate_options(values)
        if connection:
            await hass.async_add_executor_job(partial(request, values["eos_url"].rstrip("/") + "/v1/config",
                                                       timeout=eos_timeout(values.get("eos_timeout_s", EOS_TIMEOUT_S))))
    except (ValueError, TypeError, KeyError) as error:
        configuration_failure(hass, stage, error)
        return plugin_configuration_error(getattr(error,'plugin_identifier',None),error)
    except OSError as error:
        configuration_failure(hass, stage, error)
        return {"base": "cannot_connect"}
    configuration_success(hass, stage)
    return {}


class ConfigFlow(DeviceFormMixin, PluginFormMixin, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self.values = {**DEFAULTS, "devices":"[]", "wallbox_type":"none", "vehicle_resource":"", "heat_entity":"", "car_soc_entity":""}

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self._step("connection", user_input)

    async def _step(self, group, user_input):
        errors = {}
        if user_input is not None:
            if group == "sensors":
                user_input = {**dict.fromkeys((*SENSOR_OPTIONS,'backup_mode_entity'), ""), "weather_entity":"", **user_input}
            if group == "history" and user_input.get("influx_password_env") and not user_input.get("influx_password"):
                user_input = {**user_input, "influx_password": ""}
            try:
                values = connection_values(self.values,user_input) if group == 'connection' else {**self.values, **user_input}
                errors = await check(self.hass, values, group == "connection", stage=group)
            except (ValueError,TypeError,KeyError) as error:
                configuration_failure(self, group, error)
                errors={'base':'invalid_config'}
            if not errors:
                self.values = values
                groups = list(GROUPS)
                position = groups.index(group) + 1
                if position == len(groups):
                    return self.async_create_entry(title="EOS Energiezentrale", data=self.values)
                if groups[position] == "hardware":
                    return await self.async_step_hardware()
                return await self._step(groups[position], None)
        return self.async_show_form(step_id="user" if group == "connection" else group,
                                    data_schema=schema_for(group, {**self.values, **(user_input or {})}),
                                    errors=errors)

    async def async_step_sensors(self, user_input=None):
        return await self._step("sensors", user_input)

    async def async_step_hardware(self, user_input=None):
        if user_input is None:
            return await self.async_step_devices()
        return await self._hardware_selection(user_input)

    async def async_step_limits(self, user_input=None):
        return await self._step("limits", user_input)

    async def async_step_history(self, user_input=None):
        return await self._step("history", user_input)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OptionsFlow()


class OptionsFlow(DeviceFormMixin, PluginFormMixin, config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        return await show_menu(self,'options','init',[
            'devices' if group=='hardware' else group for group in GROUPS]+['vehicles'])

    async def _step(self, group, user_input):
        if group == "sensors" and user_input is not None:
            user_input = {**dict.fromkeys((*SENSOR_OPTIONS,'backup_mode_entity'), ""), "weather_entity":"", **user_input}
        if group == "history" and user_input and user_input.get("influx_password_env") and not user_input.get("influx_password"):
            user_input = {**user_input, "influx_password": ""}
        base = {**DEFAULTS, **self.config_entry.data, **self.config_entry.options}
        values = {**base, **(user_input or {})}
        errors = {}
        if user_input is not None:
            try:
                if group == 'connection': values=connection_values(base,user_input)
                errors = await check(self.hass, values, group == "connection", stage=group)
            except (ValueError,TypeError,KeyError) as error:
                configuration_failure(self, group, error)
                errors={'base':'invalid_config'}
            if not errors:
                return self.async_create_entry(title="", data=values)
            if group == 'connection': values={**base,**user_input}
        return self.async_show_form(step_id=group, data_schema=schema_for(group, values), errors=errors)

    async def async_step_connection(self, user_input=None):
        return await self._step("connection", user_input)

    async def async_step_sensors(self, user_input=None):
        return await self._step("sensors", user_input)

    async def async_step_hardware(self, user_input=None):
        if user_input is None:
            return await self.async_step_devices()
        return await self._hardware_selection(user_input)

    async def async_step_limits(self, user_input=None):
        return await self._step("limits", user_input)

    async def async_step_history(self, user_input=None):
        return await self._step("history", user_input)


    def _vehicle_values(self):
        return {**DEFAULTS,**self.config_entry.data,**self.config_entry.options}

    def _vehicle_rows(self):
        import json
        values=self._vehicle_values()
        rows=json.loads(values.get("vehicles","[]"))
        if not rows and values["wallbox_type"]!="none":
            rows=[{"id":"vehicle1","name":values["vehicle_name"],"resource":values["vehicle_resource"],
                   "soc_entity":values["car_soc_entity"],"soc_scale":values["car_soc_scale"],
                   "range_entity":values.get("car_range_entity",""),
                   "capacity_wh":values["capacity_wh"],"charging_efficiency":values["charging_efficiency"],
                   "max_current_a":values["max_current_a"],"max_phases":values.get("max_phases",3),
                   "wallbox_type":values["wallbox_type"],
                   "wallbox_parameters":json.loads(values["wallbox_parameters"])}]
        return rows

    async def async_step_vehicles(self,user_input=None):
        return await show_menu(self,'options','vehicles',["vehicle_add","vehicle_edit","vehicle_remove"])

    async def _choose_vehicle(self,step_id,user_input):
        rows=self._vehicle_rows()
        if not rows:
            return self.async_abort(reason="no_vehicles")
        if user_input is None:
            return self.async_show_form(step_id=step_id,data_schema=vol.Schema({
                vol.Required("vehicle_id"):selector.SelectSelector(selector.SelectSelectorConfig(
                    options=[{"value":row["id"],"label":row.get("name",row["id"])} for row in rows]))}))
        identity=user_input.get("vehicle_id")
        if not any(row["id"]==identity for row in rows):
            return self.async_abort(reason="no_vehicles")
        return identity

    async def async_step_vehicle_remove(self,user_input=None):
        import json
        selected=await self._choose_vehicle("vehicle_remove",user_input)
        if not isinstance(selected,str):
            return selected
        rows=[row for row in self._vehicle_rows() if row["id"]!=selected]
        if rows and all(row.get("wallbox_type")=="none" for row in rows):
            # Vehicles without a wallbox need at least one wallbox to charge at.
            return self.async_abort(reason="wallbox_required")
        values={**self._vehicle_values(),"vehicles":json.dumps(rows)}
        if not rows:
            values["wallbox_type"]="none"
            values["vehicle_resource"]=""
        return self.async_create_entry(title="",data=values)

    async def async_step_vehicle_add(self,user_input=None):
        self._listed_device=None
        if user_input is not None and "id" in user_input:
            return await self._vehicle_form("vehicle_add",None,user_input)
        self._editing_vehicle = None
        return await self.async_step_vehicle_plugin(user_input)

    async def async_step_vehicle_plugin(self,user_input=None):
        if user_input is not None:
            if user_input.get('remove_device') and getattr(self,'_listed_device',None):
                return await self.async_step_device_delete()
            plugin = user_input.get("wallbox_type")
            if plugin not in WALLBOX_DRIVERS:
                configuration_failure(self, 'vehicle_plugin', ValueError('Invalid wallbox selection'))
                return self.async_abort(reason="invalid_plugin")
            configuration_success(self, 'vehicle_plugin')
            self._vehicle_plugin = plugin
            return await self.async_step_vehicle_parameters()
        old=next((row for row in self._vehicle_rows() if row['id']==self._editing_vehicle),{})
        marker=vol.Required('wallbox_type',**({'default':old['wallbox_type']} if old else {}))
        # "none": a vehicle without its own wallbox, charged at any assigned wallbox.
        choices=[{**item,"label":"No own wallbox (vehicle only)"} if item["value"]=="none" else item
                 for item in plugin_choices(WALLBOX_DRIVERS,True)]
        fields={marker:selector.SelectSelector(selector.SelectSelectorConfig(options=choices))}
        if old and getattr(self,'_listed_device',None):
            fields[vol.Optional('remove_device',default=False)]=selector.BooleanSelector()
        return self.async_show_form(step_id='vehicle_plugin',data_schema=vol.Schema(fields))

    async def async_step_vehicle_parameters(self,user_input=None):
        return await self._vehicle_form("vehicle_parameters",self._editing_vehicle,user_input)

    async def async_step_vehicle_edit(self,user_input=None):
        if user_input is None or "vehicle_id" in user_input:
            selected=await self._choose_vehicle("vehicle_edit",user_input)
            if not isinstance(selected,str):
                return selected
            self._editing_vehicle=selected
            self._listed_device='vehicle:'+selected
            return await self.async_step_vehicle_plugin()
        return await self._vehicle_form("vehicle_edit",self._editing_vehicle,user_input)

    async def _vehicle_form(self,step_id,identity,user_input):
        import json
        rows=self._vehicle_rows()
        old=next((row for row in rows if row["id"]==identity),{})
        index=len(rows)+1
        defaults={"id":identity or f"vehicle{index}","name":old.get("name","E-Auto"),
                  "resource":old.get("resource",f"ev{index}"),"soc_entity":old.get("soc_entity",""),
                  "connected_entity":old.get("connected_entity",""),
                  "soc_scale":old.get("soc_scale","factor"),"range_entity":old.get("range_entity",""),"capacity_wh":old.get("capacity_wh",77000),
                  "charging_efficiency":old.get("charging_efficiency",.9),"max_current_a":old.get("max_current_a",16),
                  "max_phases":old.get("max_phases",3)}
        plugin_id = getattr(self,"_vehicle_plugin",old.get("wallbox_type","nrgkick"))
        factory = WALLBOX_DRIVERS[plugin_id]
        if plugin_id=="none":
            # Without a wallbox the vehicle has no EOS resource of its own.
            defaults.pop("resource")
        old_parameters = old.get("wallbox_parameters",{}) if old.get("wallbox_type",plugin_id)==plugin_id else {}
        defaults["wallbox_parameters"] = old_parameters
        errors={}
        if user_input is not None:
            row={key:user_input.get(key,"") for key in ("id","name","resource","soc_entity","connected_entity","soc_scale","range_entity","capacity_wh","charging_efficiency","max_current_a")}
            # Forms of older versions do not send the phases; keep the vehicle's value.
            row["max_phases"]=user_input.get("max_phases",defaults["max_phases"])
            if identity is not None and row["id"]!=identity:
                configuration_failure(self, 'vehicle_parameters', ValueError('Vehicle identity changed'), plugin_id)
                errors={"base":"invalid_config"}
            try:
                raw = user_input.get("wallbox_parameters")
                if raw is None: raw={field.key:user_input["wallbox_"+field.key] for field in factory.configuration if "wallbox_"+field.key in user_input}
                row.update(wallbox_type=plugin_id,wallbox_parameters=configured(factory,raw))
            except (ValueError,KeyError,TypeError) as error:
                configuration_failure(self, 'vehicle_parameters', error, plugin_id)
                errors={"base":"invalid_config"}
            updated=[row if item["id"]==identity else item for item in rows]
            if identity is None:
                updated.append(row)
            values={**self._vehicle_values(),"vehicles":json.dumps(updated)}
            errors=errors or await check(self.hass,values)
            if not errors:
                configuration_success(self, 'vehicle_parameters')
                return self.async_create_entry(title="",data=values)
            defaults.update(user_input)
        fields={}
        for key,value in defaults.items():
            if key=="wallbox_parameters":
                field,value=await async_plugin_object(self,factory,value)
            elif key in {"soc_entity","range_entity"}:
                field=selector.EntitySelector(selector.EntitySelectorConfig(domain="weather" if key == "weather_entity" else "sensor"))
            elif key=="connected_entity":
                field=selector.EntitySelector(selector.EntitySelectorConfig(domain=["binary_sensor","sensor","input_boolean"]))
            elif key=="soc_scale":
                field=selector.SelectSelector(selector.SelectSelectorConfig(options=["factor","percent"]))
            elif key in {"capacity_wh","max_current_a"}:
                field=vol.Coerce(int)
            elif key=="max_phases":
                field=vol.Coerce(int)
            elif key=="charging_efficiency":
                field=vol.Coerce(float)
            else:
                field=str
            optional=key in {"soc_entity","range_entity","connected_entity"}
            marker=vol.Optional if optional else vol.Required
            fields[marker(key,**({} if optional and not value else {"default":value}))]=field
        return self.async_show_form(step_id=step_id,data_schema=vol.Schema(fields),errors=errors)
