"""Fields of a Home Assistant form as the browser gets them."""
from homeassistant.data_entry_flow import section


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
