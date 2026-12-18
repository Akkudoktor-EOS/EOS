"""HA form fields generated from the configuration descriptors of the installed plugins.

Every ``PluginField`` becomes its own form field: an entity picker filtered by its domains, a
list for choices, a switch, a number or a text box. A device page shows only some fields of a
plugin (``device_pages.py``). JSON fields (mappings of modes or states) and rarely changed fields
with a valid default sit in a collapsed section "Erweitert". Home Assistant shows field errors only
at the top level, so an error inside the section or on another page is named in the form error.

Labels and help texts are translations of the step (``data`` and ``data_description``), shared
by all plugins of a kind; ``tools/plugin_form_texts.py`` copies them to every step that shows
plugin fields.
"""
import json

import probatio as vol
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from ..energy.control.drivers import BATTERY_DRIVERS
from ..energy.sdk.failures import PluginParameterError
from ..energy.sdk.parameters import parameters
from .device_pages import advanced as collapsed

ADVANCED = 'advanced'


def needed(key, value=None):
    """The marker of a field that must be filled in.

    Required with the known value; without one optional, so that it starts empty and the page says what is
    missing. The browser fills an empty required number with its minimum ("1 kWh") and sends it with "Weiter".
    """
    return vol.Required(key, description={'suggested_value': value}) if value not in (None, '') else vol.Optional(key)


class FoldedSchema(vol.Schema):
    """A form whose collapsed sections a caller may leave out.

    The key of a section carries no default. With one, Home Assistant's form starts the section as that
    (empty) default instead of the defaults of its fields and then refuses to send the page: "not all required
    fields are filled in". A caller that omits a section gets the defaults of its fields here instead.
    """

    def __call__(self, data):
        if isinstance(data, dict):
            for key, control in self.schema.items():
                if not isinstance(key, vol.Optional) or not isinstance(control, section) or key.schema in data:
                    continue
                try:
                    data = {**data, key.schema: control.schema({})}
                except vol.Invalid:
                    continue
        return super().__call__(data)
# Sensor fields that read a power (W/kW) or a voltage: the picker offers only such sensors.
DEVICE_CLASSES = {key: 'power' for key in ('charge_power', 'discharge_power', 'solar', 'inverter_ac', 'grid',
                                           'battery_power', 'house_total', 'power')}
DEVICE_CLASSES['battery_voltage'] = 'voltage'
# What a wrong entity is called in the form error, by the domains a field accepts.
ENTITY_CATEGORIES = {'sensor': 'sensor', 'binary_sensor': 'binary_sensor', 'switch': 'switch', 'select': 'select',
                     'input_select': 'select', 'number': 'number', 'input_number': 'number'}
ENTITY_ERRORS = frozenset({'pick_sensor', 'pick_select', 'pick_number', 'pick_switch', 'pick_binary_sensor',
                           'pick_select_sensor', 'pick_number_select_sensor'})
KIND_ERRORS = {'number': 'enter_number', 'boolean': 'pick_on_off', 'choice': 'pick_choice', 'text': 'enter_text',
               'password': 'enter_text'}
# Errors the plugin fields can show; every flow that shows plugin fields translates them.
FIELD_ERRORS = ENTITY_ERRORS | set(KIND_ERRORS.values()) | {'pick_entity', 'value_rejected', 'advanced_invalid',
                                                            'other_page_invalid'}


class OptionalEntitySelector(selector.EntitySelector):
    """An entity picker that may stay empty."""

    def __call__(self, value):
        return '' if value in ('', None) else super().__call__(value)


def plugin_configuration_error(plugin, error):
    """Expose translated, fixed parameter errors without raw exception content."""
    if plugin=='victron_modbus' and isinstance(error,PluginParameterError):
        keys={field.key for field in BATTERY_DRIVERS['victron_modbus'].configuration}
        return {'base':'victron_'+error.parameter if error.parameter in keys else 'victron_parameters'}
    return {'base':'invalid_config'}


def entity_error(field):
    """The form error for an entity of the wrong kind, e.g. 'pick_select_sensor'."""
    categories = {ENTITY_CATEGORIES[domain] for domain in field.domains if domain in ENTITY_CATEGORIES}
    key = 'pick_' + '_'.join(sorted(categories))
    return key if key in ENTITY_ERRORS else 'pick_entity'


def _control(factory, field):
    if field.kind == 'entity':
        device_class = DEVICE_CLASSES.get(field.key) if field.domains == ('sensor',) else None
        config = selector.EntitySelectorConfig(domain=list(field.domains),
                                               **({'device_class': device_class} if device_class else {}))
        return selector.EntitySelector(config) if field.required else OptionalEntitySelector(config)
    if field.kind == 'boolean':
        return selector.BooleanSelector()
    if field.kind == 'choice':
        return selector.SelectSelector(selector.SelectSelectorConfig(
            options=list(field.choices), mode=selector.SelectSelectorMode.DROPDOWN,
            translation_key=f'plugin_{factory.info.kind}_{factory.info.identifier}_{field.key}'))
    if field.kind == 'number':
        # HA defaults to step=1, which rejects fractional plugin parameters in the browser.
        # Hardware-specific ranges and integer constraints remain backend validations.
        return selector.NumberSelector(selector.NumberSelectorConfig(mode=selector.NumberSelectorMode.BOX, step='any'))
    return selector.TextSelector(selector.TextSelectorConfig(
        multiline=field.kind == 'json',
        type=selector.TextSelectorType.PASSWORD if field.kind == 'password' else selector.TextSelectorType.TEXT))


def _marker(field, value):
    """Required or optional; a known value prefilled, a stored secret never sent back."""
    shown = value not in (None, '') and field.kind != 'password'
    if field.kind in ('boolean', 'choice', 'number') and field.required and shown:
        return vol.Required(field.key, default=value)
    # Suggested only: a cleared optional field must not get its old value back.
    description = {'suggested_value': value} if shown else {}
    return (vol.Required if field.required else vol.Optional)(field.key, description=description)


def plugin_fields(factory, supplied=None, shown=None, suggestions=None, hidden=(), exists=None, extra=None):
    """Form fields of a plugin's configuration, prefilled with ``supplied``, ``suggestions`` or the defaults.

    ``shown`` limits the form to some fields of the plugin (a device page); default all. ``hidden`` are
    collapsed as well. With ``exists`` (entity id -> bool) the default entity of a plugin is prefilled only
    if this Home Assistant has it: the ids of another installation are no help. ``extra`` are further fields
    of the collapsed section.
    """
    supplied = supplied or {}
    suggestions = suggestions or {}
    if isinstance(supplied, str):
        supplied = json.loads(supplied)
    fields, section_fields = {}, {}
    for field in factory.configuration if shown is None else shown:
        value = supplied.get(field.key, field.default)
        if field.kind == 'entity' and exists is not None and field.key not in supplied and value and not exists(value):
            value = ''
        if value in (None, '') and suggestions.get(field.key):
            value = suggestions[field.key]
        if field.kind == 'json':
            text = json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else str(value or '')
            section_fields[vol.Required(field.key, default=text)] = _control(factory, field)
        elif collapsed(field, hidden):
            section_fields[_marker(field, value)] = _control(factory, field)
        else:
            fields[_marker(field, value)] = _control(factory, field)
    section_fields.update(extra or {})
    if section_fields:
        fields[vol.Optional(ADVANCED)] = section(vol.Schema(section_fields), {'collapsed': True})
    return fields


def plugin_input(factory, user_input, shown=None, hidden=()):
    """The plugin parameters of a submitted form; an empty optional field is empty, not its default.

    A section the browser did not send leaves its fields as they were.
    """
    sent_section = isinstance(user_input.get(ADVANCED), dict)
    section_values = user_input.get(ADVANCED) or {}
    values = {}
    for field in factory.configuration if shown is None else shown:
        inside = collapsed(field, hidden)
        source = section_values if inside else user_input
        if field.key in source:
            values[field.key] = source[field.key]
        elif (not inside or sent_section) and not field.required and field.kind in ('entity', 'text', 'password', 'number'):
            values[field.key] = None if field.kind == 'number' else ''
    return values


def _passes_type_check(field, value):
    try:
        parameters((field,), {field.key: value})
    except PluginParameterError:
        return False
    return True


def plugin_field_errors(factory, values, error, shown=None, hidden=()):
    """Form errors for a rejected plugin configuration, on the field it names where possible.

    ``shown`` are the fields of the page; an error of a field elsewhere is a form error.
    """
    fields = {field.key: field for field in factory.configuration}
    field = fields.get(getattr(error, 'parameter', None)) if isinstance(error, PluginParameterError) else None
    if field is None:
        return plugin_configuration_error(factory.info.identifier, error)
    victron = factory.info.identifier == 'victron_modbus'
    if shown is not None and field.key not in {row.key for row in shown}:
        return {'base': 'victron_' + field.key if victron else 'other_page_invalid'}
    if collapsed(field, hidden):
        # The section of the field does not show errors of its own.
        return {'base': 'victron_' + field.key if victron and field.kind != 'json' else 'advanced_invalid'}
    if victron:
        # Victron has its own messages with the allowed values of each field.
        return {field.key: 'victron_' + field.key}
    value = values.get(field.key, field.default)
    # Empty, e.g. an optional field the plugin still needs in this combination, or of the wrong kind.
    if value in (None, '') or not _passes_type_check(field, value):
        return {field.key: entity_error(field) if field.kind == 'entity' else KIND_ERRORS.get(field.kind, 'enter_text')}
    return {field.key: 'value_rejected'}


def page_errors(factory, values, shown, hidden=()):
    """Errors of the fields of one page on their own, before the whole device can be checked."""
    for field in shown:
        value = values.get(field.key, field.default)
        if value in (None, '') and not field.required:
            continue
        if value in (None, '') or not _passes_type_check(field, value):
            return plugin_field_errors(factory, values, PluginParameterError('Invalid ' + field.key, field.key), shown,
                                       hidden)
    return {}


def configured(factory,values):
    checked = parameters(factory.configuration,values)
    factory(None,checked)  # Constructor and entity-map validation, no device access.
    return checked
