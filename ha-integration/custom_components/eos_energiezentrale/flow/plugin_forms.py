"""HA forms generated exclusively from installed plugin configuration descriptors."""
import json
from homeassistant.helpers import selector

from ..energy.control.drivers import BATTERY_DRIVERS
from ..energy.sdk.parameters import parameters
from .translations import _translations, flow_language
from ..energy.sdk.failures import PluginParameterError


def plugin_configuration_error(plugin, error):
    """Expose translated, fixed parameter errors without raw exception content."""
    if plugin=='victron_modbus' and isinstance(error,PluginParameterError):
        keys={field.key for field in BATTERY_DRIVERS['victron_modbus'].configuration}
        return {'base':'victron_'+error.parameter if error.parameter in keys else 'victron_parameters'}
    return {'base':'invalid_config'}


def plugin_choices(registry,include_none=True):
    return [{"value":key,"label":factory.info.name} for key,factory in registry.items() if include_none or key!="none"]


def plugin_object(factory,supplied=None,labels=None,choice_labels=None):
    supplied = supplied or {}
    if isinstance(supplied,str): supplied = json.loads(supplied)
    fields = {}
    defaults = {}
    labels=labels or {};choice_labels=choice_labels or {}
    translation_key = f'plugin_{factory.info.kind}_{factory.info.identifier}'
    for field in factory.configuration:
        value = supplied.get(field.key,field.default)
        if field.kind=="entity":
            control = selector.EntitySelector(selector.EntitySelectorConfig(domain=list(field.domains)))
        elif field.kind=="boolean": control = selector.BooleanSelector()
        elif field.kind=="choice":
            translated=choice_labels.get(field.key,{})
            options=([{'value':option,'label':translated.get(option) or option} for option in field.choices]
                     if translated else list(field.choices))
            control = selector.SelectSelector(selector.SelectSelectorConfig(
                options=options,translation_key=f'{translation_key}_{field.key}'))
        elif field.kind=="number":
            # HA defaults to step=1, which rejects fractional plugin parameters in the browser.
            # Hardware-specific ranges and integer constraints remain backend validations.
            control = selector.NumberSelector(selector.NumberSelectorConfig(mode=selector.NumberSelectorMode.BOX,step='any'))
        else:
            control = selector.TextSelector(selector.TextSelectorConfig(multiline=field.kind=="json",
                type=selector.TextSelectorType.PASSWORD if field.kind=="password" else selector.TextSelectorType.TEXT))
            if field.kind=="json" and isinstance(value,dict): value = json.dumps(value,ensure_ascii=False)
        descriptor = {"label":labels.get(field.key) or field.label,"required":field.required,"selector":control}
        # A stored secret is never sent back to the browser as a default value.
        if value is not None and value!="" and field.kind!="password":
            descriptor["default"] = value
            defaults[field.key] = value
        fields[field.key] = descriptor
    return selector.ObjectSelector(selector.ObjectSelectorConfig(fields=fields,translation_key=translation_key)), defaults


def _plugin_labels(language,translation_key,choices):
    english=_translations('en').get('selector',{})
    translated=_translations(language).get('selector',{})
    labels={}
    for resource in (english,translated):
        labels.update({key:value['name'] for key,value in resource.get(translation_key,{}).get('fields',{}).items()
                       if value.get('name')})
    options={}
    for key in choices:
        selector_key=f'{translation_key}_{key}'
        options[key]={}
        for resource in (english,translated):
            options[key].update({value:label for value,label in resource.get(selector_key,{}).get('options',{}).items() if label})
    return labels,options


async def async_plugin_object(flow,factory,supplied=None):
    """Send translated labels even when an inner HA dialog lacks localizeValue."""
    key=f'plugin_{factory.info.kind}_{factory.info.identifier}'
    choices=tuple(field.key for field in factory.configuration if field.kind=='choice')
    labels,options=await flow.hass.async_add_executor_job(_plugin_labels,flow_language(flow),key,choices)
    return plugin_object(factory,supplied,labels,options)


def configured(factory,values):
    checked = parameters(factory.configuration,values)
    factory(None,checked)  # Constructor and entity-map validation, no device access.
    return checked
