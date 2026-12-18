"""The physical checks of the limit maps and of the heat pump COP, against the packaged battery profiles of EOS main."""
from copy import deepcopy
import json
from pathlib import Path
from random import Random
import time

import pytest

from custom_components.eos_energiezentrale.energy.eos.profile_checks import (
    LIMIT_MAPS, _unimodal_below, carnot_cop, check_cop, fix_limit_maps, limit_map_issues)

FIXTURES = Path(__file__).parents[2] / 'fixtures' / 'eos_profiles' / 'battery'


def profile(name='generic-lfp'):
    return json.loads((FIXTURES / f'{name}.json').read_text(encoding='utf-8'))


def codes(document):
    return {(item['map'], item['code']) for item in limit_map_issues(document)}


@pytest.mark.parametrize('name', ['generic-lfp', 'generic-ev', 'legacy-flat'])
def test_the_packaged_limit_maps_are_consistent(name):
    assert limit_map_issues(profile(name)) == []


def test_each_rule_of_the_limit_maps_is_named():
    document = profile()
    document['charge_limit_crate']['values'][8][1] = -0.1
    assert ('charge_limit_crate', 'negative') in codes(document)
    document = profile()
    document['charge_limit_crate']['values'][2][0] = 0.3  # -5 degC: charging is forbidden below 0
    assert ('charge_limit_crate', 'outside_not_zero') in codes(document)
    document = profile()
    document['discharge_limit_crate']['values'][16] = [0.4] * 4  # 60 degC is allowed, but 65 would not be: use the axis end
    document['hard_cutoffs']['discharge_allowed_above_degC'] = 55.0
    assert ('discharge_limit_crate', 'outside_not_zero') in codes(document)
    document = profile()
    document['charge_limit_crate']['values'][3] = [0.9] * 4  # a second hump at the cold end
    assert ('charge_limit_crate', 'not_unimodal') in codes(document)
    document = profile()
    document['charge_limit_crate']['values'][12][3] = 2.0
    assert codes(document) == {('charge_limit_crate', 'charge_rises_when_full')}
    document = profile()
    document['discharge_limit_crate']['values'][9][0] = 0.9
    assert codes(document) == {('discharge_limit_crate', 'discharge_falls_when_empty')}


def test_a_map_that_is_not_shaped_like_a_limit_map_is_left_to_eos():
    document = profile()
    document['charge_limit_crate']['values'] = [[1.0]]
    assert limit_map_issues(document) == []
    assert limit_map_issues({}) == []
    assert fix_limit_maps({}) == {}


def test_the_fix_changes_only_the_limit_maps_never_raises_a_limit_and_leaves_a_consistent_document_alone():
    consistent = profile()
    assert fix_limit_maps(consistent) == consistent
    document = profile()
    document['charge_limit_crate']['values'][12][3] = 2.0
    document['discharge_limit_crate']['values'][9][0] = 0.9
    fixed = fix_limit_maps(document)
    assert limit_map_issues(fixed) == []
    assert {key: value for key, value in fixed.items() if key not in LIMIT_MAPS} == {key: value for key, value in document.items() if key not in LIMIT_MAPS}
    for name in LIMIT_MAPS:
        for before, after in zip(document[name]['values'], fixed[name]['values']):
            assert all(right <= left for left, right in zip(before, after))
    # The document the editor sent is untouched.
    assert document['charge_limit_crate']['values'][12][3] == 2.0


def test_whatever_numbers_a_person_typed_the_fix_ends_in_consistent_maps_that_never_exceed_them():
    random = Random(5)
    for _ in range(300):
        document = profile()
        for name in LIMIT_MAPS:
            document[name]['values'] = [[round(random.uniform(-0.2, 1.2), 3) for _ in document['axes']['soc_percent']] for _ in document['axes']['temperature_degC']]
        fixed = fix_limit_maps(document)
        assert limit_map_issues(fixed) == []
        for name in LIMIT_MAPS:
            assert all(right <= max(left, 0.0) + 1e-9 for before, after in zip(document[name]['values'], fixed[name]['values']) for left, right in zip(before, after))
        assert fix_limit_maps(fixed) == fixed


def test_the_carnot_cop_is_the_delivery_temperature_over_the_lift_in_kelvin():
    assert carnot_cop(7, 35) == pytest.approx(308.15 / 28)
    assert carnot_cop(-7, 35) == pytest.approx(308.15 / 42)
    assert carnot_cop(35, 35) is None and carnot_cop(40, 35) is None


def test_a_cop_that_obeys_physics_has_no_issue_and_a_cell_above_the_carnot_limit_is_clamped_to_it():
    good = check_cop([-7, 7], [35, 45], [[2.6, 2.2], [4.1, 3.3]])
    assert good == {'issues': [], 'clamped': [[2.6, 2.2], [4.1, 3.3]], 'clamped_cells': 0}
    over = check_cop([-7, 7], [35, 45], [[9.0, 2.2], [4.1, 3.3]])
    assert over['clamped'][0][0] == 7.33 and over['clamped'][0][1:] == [2.2] and over['clamped_cells'] == 1
    assert {'code': 'above_carnot', 'row': 0, 'col': 0} in over['issues']
    # The clamped value obeys the limit itself.
    assert check_cop([-7, 7], [35, 45], over['clamped'])['clamped_cells'] == 0


def test_a_cop_must_be_above_one_rise_with_the_outdoor_and_fall_with_the_delivery_temperature():
    assert [item['code'] for item in check_cop([7], [35], [[0.9]])['issues']] == ['not_above_one']
    rising = check_cop([-7, 7], [35], [[3.0], [2.5]])
    assert {'code': 'not_rising_with_outdoor', 'row': 1, 'col': 0} in rising['issues']
    falling = check_cop([7], [35, 45], [[3.0, 3.4]])
    assert {'code': 'not_falling_with_delivery', 'row': 0, 'col': 1} in falling['issues']
    # Empty cells are skipped, a delivery temperature that is not above the outdoor air has no limit.
    assert check_cop([7, 40], [35, 45], [[4.0, None], [None, 30.0]])['issues'] == []


def _unimodal_below_slowly(values):
    """The first version of ``_unimodal_below``: every peak builds both running minima again (cubic in the number of values)."""
    best = None
    for peak in range(len(values)):
        rising = [min(values[index:peak + 1]) for index in range(peak + 1)]
        falling = [min(values[peak:index + 1]) for index in range(peak, len(values))]
        candidate = rising[:-1] + falling
        total = sum(candidate)
        if best is None or total > best[0] + 1e-9:
            best = (total, candidate)
    return best[1] if best else list(values)


def test_the_unimodal_sequence_below_a_column_is_the_same_as_before_but_found_in_linear_time():
    random = Random(11)
    for size in (1, 2, 3, 7, 25, 60):
        for _ in range(200):
            values = [round(random.uniform(0, 1.5), random.choice((1, 2, 6))) for _ in range(size)]
            answer = _unimodal_below(values)
            assert answer == _unimodal_below_slowly(values)
            assert all(item <= entered for item, entered in zip(answer, values))
            peak = max(range(size), key=lambda index: answer[index])
            assert answer[:peak + 1] == sorted(answer[:peak + 1]) and answer[peak:] == sorted(answer[peak:], reverse=True)
    assert _unimodal_below([]) == []


def test_a_large_limit_map_is_fixed_in_a_moment():
    document = profile()
    rows, cols = 300, 21
    random = Random(3)
    document['axes'] = {'temperature_degC': [float(row - 100) for row in range(rows)], 'soc_percent': [5.0 * col for col in range(cols)]}
    document['hard_cutoffs'] = {}
    for name in LIMIT_MAPS:
        document[name]['values'] = [[random.uniform(0.0, 1.0) for _ in range(cols)] for _ in range(rows)]
    started = time.perf_counter()
    fixed = fix_limit_maps(document)
    assert time.perf_counter() - started < 3.0
    assert limit_map_issues(fixed) == []


def test_the_fix_writes_back_every_value_it_does_not_have_to_change_exactly_as_it_was_entered():
    document = profile()
    for name in LIMIT_MAPS:
        document[name]['values'] = [[0.123456789 * (1 + 0.5 * column) / (1 + row) for column in range(len(document['axes']['soc_percent']))]
                                    for row in range(len(document['axes']['temperature_degC']))]
    document['charge_limit_crate']['values'][12][3] = 2.0
    fixed = fix_limit_maps(document)
    for name in LIMIT_MAPS:
        entered = {value for line in document[name]['values'] for value in line}
        # A new value is 0 or a lowered neighbour, so one of the entered numbers and never a rounded one.
        assert all(value in entered or value == 0.0 for line in fixed[name]['values'] for value in line)
        # Some stay as they were, with all their digits: rounding them to six decimals would change them.
        assert any(new == old != round(old, 6) for before, after in zip(document[name]['values'], fixed[name]['values']) for old, new in zip(before, after))
