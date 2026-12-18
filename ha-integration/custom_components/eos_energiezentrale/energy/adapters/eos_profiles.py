"""EOS profile store and device assignments over the REST API: one request per method, no decisions.

Endpoints (EOS 0.4.1): ``/v1/profile`` (kinds), ``/v1/profile/{kind}`` (profiles), ``/v1/profile/{kind}/schema``,
``/v1/profile/{kind}/{name}`` (GET, PUT, DELETE), ``/v1/config/devices`` and ``PUT /v1/config/{path}`` for the devices,
``PUT /v1/config/file`` to keep the configuration. EOS has no endpoint for the catalog of heat pump presets; the
names of the presets are part of its OpenAPI schema.
"""
import json
from urllib.error import HTTPError
from urllib.parse import quote

from ..eos.profile_maps import DEVICE_ID, DEVICE_TYPES, NAME, PROFILE_KINDS
from ..sdk.http import configuration_lock, request

# The panel shows the message EOS gives with a refusal; it is cut here, so a long validation report stays readable.
MESSAGE_LIMIT = 600


def eos_message(error):
    """The message EOS sent with an HTTP error (the ``detail`` of its problem document), cleaned for the panel.

    EOS says what is wrong with a profile it refuses ("efficiency values must be in the range (0, 1]"). Only this
    text is passed on, never the URL or the raw response; None if EOS sent none.
    """
    try:
        body = json.loads(error.read(8192))
    except (OSError, ValueError, AttributeError):
        return None
    text = next((body[key] for key in ('detail', 'title') if isinstance(body, dict) and isinstance(body.get(key), str)), None)
    if text is None:
        return None
    cleaned = ' '.join(''.join(character if character.isprintable() else ' ' for character in text).split())
    return cleaned[:MESSAGE_LIMIT] or None


def _name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError('Invalid profile name')
    return quote(value, safe='')


def _kind(value):
    if value not in PROFILE_KINDS:
        raise ValueError('Invalid profile kind')
    return value


class ProfileAccess:
    """The profile and device endpoints of one EOS; ``eos`` is the ``EOS`` client of the integration."""

    def __init__(self, eos):
        self.url = eos.url

    def lock(self):
        """Configuration changes to this EOS are made one at a time, also by the other writers of the integration."""
        return configuration_lock(self.url)

    def kinds(self):
        """The profile kinds EOS knows; None for an EOS without the profile store."""
        try:
            kinds = request(self.url + '/v1/profile')
        except HTTPError as error:
            if error.code in (404, 405):
                return None
            raise
        if not isinstance(kinds, list) or not all(isinstance(kind, str) for kind in kinds):
            raise ValueError('Invalid EOS profile kinds')
        return kinds

    def entries(self, kind):
        entries = request(f'{self.url}/v1/profile/{_kind(kind)}')
        if not isinstance(entries, list):
            raise ValueError('Invalid EOS profile list')
        return entries

    def schema(self, kind):
        schema = request(f'{self.url}/v1/profile/{_kind(kind)}/schema')
        if not isinstance(schema, dict):
            raise ValueError('Invalid EOS profile schema')
        return schema

    def document(self, kind, name):
        document = request(f'{self.url}/v1/profile/{_kind(kind)}/{_name(name)}')
        if not isinstance(document, dict):
            raise ValueError('Invalid EOS profile')
        return document

    def save_document(self, kind, name, document):
        """Validate and store a profile as user profile; EOS answers with the stored document."""
        saved = request(f'{self.url}/v1/profile/{_kind(kind)}/{_name(name)}', method='PUT', payload=document)
        if not isinstance(saved, dict):
            raise ValueError('Invalid EOS profile answer')
        return saved

    def delete_document(self, kind, name):
        """Delete a user profile (``DELETE /v1/profile/{kind}/{name}``); a packaged profile of that name applies again."""
        request(f'{self.url}/v1/profile/{_kind(kind)}/{_name(name)}', method='DELETE')

    def devices(self):
        devices = request(self.url + '/v1/config/devices')
        if not isinstance(devices, dict):
            raise ValueError('Invalid EOS device configuration')
        return devices

    def heat_pump(self, identity):
        """The heat pump configuration of a heat source (``devices/heat_sources/{id}/heat_pump``)."""
        return request(self.config_path('heat_pump', identity, 'heat_pump'))

    def config_path(self, device_type, identity, field):
        if not isinstance(identity, str) or not DEVICE_ID.fullmatch(identity):
            raise ValueError('Invalid device id')
        collection = DEVICE_TYPES[device_type][0]
        return f'{self.url}/v1/config/devices/{collection}/{quote(identity, safe="")}/{field}'

    def set_device_value(self, device_type, identity, field, value):
        """PUT one value of a device (``/v1/config/devices/{collection}/{id}/{field}``); a nested field uses ``a/b``."""
        request(self.config_path(device_type, identity, field), method='PUT', payload=value)

    def persist(self):
        """Write the running configuration to the EOS configuration file (``PUT /v1/config/file``)."""
        request(self.url + '/v1/config/file', method='PUT')

    def heat_pump_presets(self):
        """Names of the catalog heat pump presets of this EOS, read from its OpenAPI schema; empty if not found."""
        document = request(self.url + '/openapi.json')
        try:
            options = document['components']['schemas']['HeatPumpConfiguration']['properties']['preset']['anyOf']
        except (KeyError, TypeError):
            return ()
        names = next((option.get('enum') for option in options if isinstance(option, dict) and 'enum' in option), None)
        if not isinstance(names, list):
            return ()
        return tuple(sorted(name for name in names if isinstance(name, str) and NAME.fullmatch(name)))
