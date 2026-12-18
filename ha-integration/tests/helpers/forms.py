"""Fields of a Home Assistant form as the browser gets them."""
import probatio as vol
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv


def form_fields(result):
    """Field name -> (schema key, selector), with the fields of sections at the top level."""
    found = {}
    for key, value in result['data_schema'].schema.items():
        if isinstance(value, section):
            found.update({str(inner): (inner, control) for inner, control in value.schema.schema.items()})
        else:
            found[str(key)] = (key, value)
    return found


def suggested(marker):
    """The value a field shows: its default or its suggested value."""
    if callable(getattr(marker, 'default', None)):
        value = marker.default()
        if value is not None:
            return value
    return (marker.description or {}).get('suggested_value')


def browser_view(result):
    """The fields of a form as Home Assistant sends them to the browser."""
    return vol.to_field_list(result['data_schema'], custom_serializer=cv.custom_serializer)


def browser_start(fields):
    """What the browser's form holds before the user touches it (``computeInitialHaFormData`` of the frontend)."""
    data = {}
    for field in fields:
        suggested_value = (field.get('description') or {}).get('suggested_value')
        if suggested_value is not None:
            data[field['name']] = suggested_value
        elif 'default' in field:
            data[field['name']] = field['default']
        elif field.get('type') == 'expandable':
            inner = browser_start(field['schema'])
            if field.get('required') or inner:
                data[field['name']] = inner
    return data


def browser_missing(fields, data):
    """Required fields the browser reports as empty; with any, it does not send the page."""
    missing = []
    for field in fields:
        value = data.get(field['name'])
        if field.get('type') == 'expandable':
            if value is not None or field.get('required'):
                missing += [f"{field['name']}.{name}" for name in browser_missing(field['schema'], value or {})]
        elif field.get('required') and value in ('', None):
            missing.append(field['name'])
    return missing


def browser_invented(fields, prefix=''):
    """Required number and time fields without a value: the browser fills them with the minimum or midnight.

    The user sees a value nobody entered ("1 kWh") and sends it with "Weiter"."""
    invented = []
    for field in fields:
        if field.get('type') == 'expandable':
            invented += browser_invented(field['schema'], f"{prefix}{field['name']}.")
        elif (field.get('required') and 'default' not in field
              and (field.get('description') or {}).get('suggested_value') is None
              and set(field.get('selector') or {}) & {'number', 'time', 'duration'}):
            invented.append(prefix + field['name'])
    return invented
