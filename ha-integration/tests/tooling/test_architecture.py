"""Import rules of the energy core (ports and adapters); checked statically, without importing modules."""
import ast

import pytest

from helpers.common import ROOT

PACKAGE = 'custom_components.eos_energiezentrale'
ENERGY = PACKAGE + '.energy'
SOURCE = ROOT / 'custom_components' / 'eos_energiezentrale'


def module_name(path):
    parts = list(path.relative_to(ROOT).with_suffix('').parts)
    if parts[-1] == '__init__':
        parts.pop()
    return '.'.join(parts)


def imports(path):
    """Absolute names of every module a file imports, including lazy imports inside functions."""
    module = module_name(path)
    package = module if path.name == '__init__.py' else module.rsplit('.', 1)[0]
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split('.')[:len(package.split('.')) - node.level + 1]
                target = '.'.join(base + ([node.module] if node.module else []))
            else:
                target = node.module
            found.add(target)
            # ``from package import module`` imports the submodule.
            found |= {f'{target}.{alias.name}' for alias in node.names
                      if (ROOT / f'{target}.{alias.name}'.replace('.', '/')).with_suffix('.py').exists()
                      or (ROOT / f'{target}.{alias.name}'.replace('.', '/') / '__init__.py').exists()}
    return found


def files(package):
    return sorted((SOURCE / package.replace('.', '/')).rglob('*.py'))


def inside(name, *packages):
    return any(name == package or name.startswith(package + '.') for package in packages)


def internal(path):
    return {name for name in imports(path) if inside(name, PACKAGE)}


def violations(package, allowed):
    return sorted(f'{module_name(path)} -> {name}' for path in files(package)
                  for name in internal(path) if not inside(name, *allowed))


def test_the_energy_core_does_not_depend_on_home_assistant():
    problems = sorted(f'{module_name(path)} -> {name}' for path in files('energy') for name in imports(path)
                      if inside(name, 'homeassistant') or (inside(name, PACKAGE) and not inside(name, ENERGY)))
    assert problems == []


def test_the_plugin_sdk_is_self_contained():
    assert violations('energy/sdk', [ENERGY + '.sdk']) == []


def test_plugins_only_use_the_sdk_and_shared_transports():
    assert violations('energy/plugins', [ENERGY + '.sdk', ENERGY + '.plugins']) == []


def test_the_model_has_no_dependencies_beyond_the_sdk():
    assert violations('energy/model', [ENERGY + '.model', ENERGY + '.sdk']) == []


def test_only_the_plugin_registry_knows_concrete_plugins():
    registry = ENERGY + '.control.plugin_registry'
    problems = sorted(f'{module_name(path)} -> {name}' for path in SOURCE.rglob('*.py')
                      if not inside(module_name(path), ENERGY + '.plugins', registry)
                      for name in internal(path) if inside(name, ENERGY + '.plugins'))
    assert problems == []


def test_views_only_read_and_never_control_devices_or_backends():
    forbidden = [ENERGY + '.control', ENERGY + '.plugins', ENERGY + '.adapters.eos_api',
                 ENERGY + '.adapters.influx']
    problems = sorted(f'{module_name(path)} -> {name}' for path in files('energy/views')
                      for name in internal(path) if inside(name, *forbidden))
    assert problems == []


@pytest.mark.parametrize('package', ['sdk', 'model', 'control', 'vehicles', 'measurements', 'eos',
                                     'accounting', 'views', 'adapters', 'plugins'])
def test_the_energy_root_only_holds_packages(package):
    root = SOURCE / 'energy'
    assert (root / package / '__init__.py').is_file()
    assert sorted(path.name for path in root.glob('*.py')) == ['__init__.py']


# Files Home Assistant loads by name, plus the modules its conventions expect at the top level
# (const, coordinator, entity).
INTEGRATION_ROOT = {
    '__init__.py', 'config_flow.py', 'diagnostics.py', 'const.py', 'coordinator.py', 'entity.py',
    'binary_sensor.py', 'number.py', 'select.py', 'sensor.py', 'switch.py', 'text.py',
}


def test_the_integration_root_only_holds_files_home_assistant_expects_there():
    assert {path.name for path in SOURCE.glob('*.py')} == INTEGRATION_ROOT


def test_only_the_integration_setup_registers_the_panel():
    # The panel is an entry point like the entities: it calls the coordinator, never the reverse.
    panel = PACKAGE + '.panel'
    problems = sorted(f'{module_name(path)} -> {name}' for path in SOURCE.rglob('*.py')
                      if not inside(module_name(path), panel) and module_name(path) != PACKAGE
                      for name in internal(path) if inside(name, panel))
    assert problems == []
