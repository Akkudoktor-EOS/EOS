"""Copy the labels, help texts and errors of the plugin fields to every form that shows them.

Home Assistant translates a form field per step, so the texts of the plugin fields are kept once
per kind of plugin, in the step named in ``COPIES``, and copied to the other steps that show the
same fields. The texts are shared by all plugins of that kind (``flow/plugin_forms.py``).

The first setup shows the device pages of the integration page embedded, as steps
``<type>_<step>`` of the config flow (``flow/guided_setup.py``); their texts are copies of the
subentry steps (``EMBEDDED``), with the menu options named like those steps.

Usage (project interpreter, from the repository root):
    python tools/plugin_form_texts.py          # copy into strings.json and translations/*.json
    python tools/plugin_form_texts.py --check  # exit 1 when a copy differs or a text is missing
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / 'custom_components' / 'eos_energiezentrale'
FILES = ('strings.json', 'translations/de.json', 'translations/en.json', 'translations/es.json')
# Kind of plugin: the step with the texts, then the steps that get a copy.
# The page of a storage in the first setup ("quick") shows the same fields as measurements and control.
STORAGE_CONTROL = tuple(('config_subentries', 'storage', 'step', step)
                        for step in ('quick', *(f'control_{key}' for key in ('observe', 'modes', 'setpoint', 'remote', 'device'))))
COPIES = {
    'battery': (('config_subentries', 'storage', 'step', 'measurements'), STORAGE_CONTROL),
    'inverter': (('config_subentries', 'inverter', 'step', 'measurements'), ()),
    'wallbox': (('config_subentries', 'vehicle', 'step', 'control'), ()),
}
ERRORS = (('config_subentries', 'storage', 'error'),
          (('config', 'error'), ('config_subentries', 'inverter', 'error'), ('config_subentries', 'vehicle', 'error')))
# Subentry types whose pages the first setup embeds.
EMBEDDED = ('storage', 'vehicle', 'appliance')


def plugin_keys():
    """Keys of the plain and of the JSON fields of every bundled plugin, per kind."""
    sys.path.insert(0, str(ROOT))
    from custom_components.eos_energiezentrale.energy.control.drivers import (
        BATTERY_DRIVERS, INVERTER_DRIVERS, WALLBOX_DRIVERS,
    )
    from custom_components.eos_energiezentrale.flow.plugin_forms import FIELD_ERRORS
    keys = {}
    for kind, registry in (('battery', BATTERY_DRIVERS), ('inverter', INVERTER_DRIVERS), ('wallbox', WALLBOX_DRIVERS)):
        fields = [field for factory in registry.values() for field in factory.configuration]
        keys[kind] = ({field.key for field in fields if field.kind != 'json'},
                      {field.key for field in fields if field.kind == 'json'})
    return keys, FIELD_ERRORS


def node(texts, path):
    for part in path:
        texts = texts.setdefault(part, {})
    return texts


def synced(texts, keys, errors):
    """``texts`` with the copies; raises ``KeyError`` for a text missing in its source step."""
    texts = deepcopy(texts)
    for kind, (source_path, targets) in COPIES.items():
        plain, advanced = keys[kind]
        source = node(texts, source_path)
        for key in sorted(plain):
            for area in ('data', 'data_description'):
                if not str(source.get(area, {}).get(key, '')).strip():
                    raise KeyError(f"{'.'.join(source_path)}.{area}.{key}")
        if advanced and not all(str(source.get('sections', {}).get('advanced', {}).get('data', {}).get(key, '')).strip()
                                for key in advanced):
            raise KeyError(f"{'.'.join(source_path)}.sections.advanced")
        if not str(source.get('sections', {}).get('advanced', {}).get('name', '')).strip():
            raise KeyError(f"{'.'.join(source_path)}.sections.advanced.name")
        # Rarely changed plain fields are collapsed too; their labels live in the section.
        section_texts = source.setdefault('sections', {}).setdefault('advanced', {})
        for area in ('data', 'data_description'):
            section_texts.setdefault(area, {}).update({key: source[area][key] for key in sorted(plain)})
        for target_path in targets:
            target = node(texts, target_path)
            for area in ('data', 'data_description'):
                target.setdefault(area, {}).update({key: source[area][key] for key in sorted(plain)})
            target.setdefault('sections', {})['advanced'] = deepcopy(source['sections']['advanced'])
    source = node(texts, ERRORS[0])
    for key in sorted(errors):
        if not str(source.get(key, '')).strip():
            raise KeyError(f"{'.'.join(ERRORS[0])}.{key}")
    for target_path in ERRORS[1]:
        node(texts, target_path).update({key: source[key] for key in sorted(errors)})
    embedded(texts)
    return texts


def embedded(texts):
    """The steps of the first setup that show device pages: copies of the subentry steps."""
    steps = node(texts, ('config', 'step'))
    for name in [name for name in steps if name.split('_', 1)[0] in EMBEDDED]:
        steps.pop(name)
    for kind in EMBEDDED:
        subentry = node(texts, ('config_subentries', kind))
        for step, text in subentry.get('step', {}).items():
            if step == 'reconfigure':
                continue
            copy = deepcopy(text)
            for area in ('menu_options', 'menu_option_descriptions'):
                if area in copy:
                    copy[area] = {f'{kind}_{key}': label for key, label in copy[area].items()}
            steps[f'{kind}_{step}'] = copy
        errors = node(texts, ('config', 'error'))
        for key, message in subentry.get('error', {}).items():
            errors.setdefault(key, message)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    keys, errors = plugin_keys()
    stale = []
    for name in FILES:
        path = INTEGRATION / name
        texts = json.loads(path.read_text(encoding='utf-8'))
        try:
            result = synced(texts, keys, errors)
        except KeyError as missing:
            print(f'{name}: missing text {missing}')
            return 1
        if result != texts:
            stale.append(name)
            if not args.check:
                path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if stale:
        print(('differs: ' if args.check else 'updated: ') + ', '.join(stale))
    return 1 if stale and args.check else 0


if __name__ == '__main__':
    sys.exit(main())
