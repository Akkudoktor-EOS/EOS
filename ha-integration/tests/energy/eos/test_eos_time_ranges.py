"""Times of the price pages typed as text ('10-14, 22-24') and what EOS gets from them."""
import pytest

from custom_components.eos_energiezentrale.energy.eos.guided import (
    covered, grid_fee_patch, parse_times, times_text, timed_zones,
)


@pytest.mark.parametrize(('text', 'rows'), [
    ('10-14', [('10:00', '14:00')]),
    ('10:00-14:00, 22-24', [('10:00', '14:00'), ('22:00', '00:00')]),
    ('22–06', [('22:00', '06:00')]),
    ('17 - 21; 1:30-2', [('17:00', '21:00'), ('01:30', '02:00')]),
    ('0-6 12-14', [('00:00', '06:00'), ('12:00', '14:00')]),
    # As people write times: with "Uhr" and "bis", "to" or "h".
    ('22 Uhr bis 6 Uhr', [('22:00', '06:00')]),
    ('0 bis 6 Uhr und 12:30 bis 14 Uhr', [('00:00', '06:00'), ('12:30', '14:00')]),
    ('10 to 2 and 22h-24h', [('10:00', '02:00'), ('22:00', '00:00')]),
    ('', []),
])
def test_ranges_are_read_in_the_usual_ways(text, rows):
    assert [(row['start'], row['end']) for row in parse_times(text)] == rows


@pytest.mark.parametrize(('text', 'reason'), [
    ('nachts', 'times_format'), ('10', 'times_format'), ('10 Uhr', 'times_format'), ('bis 6', 'times_format'), ('24-2', 'times_format'), ('10-25', 'times_format'),
    ('10:60-11', 'times_format'), ('24:30-1', 'times_format'), ('0-24', 'times_format'), ('10-10', 'window_empty'),
])
def test_wrong_ranges_are_refused_with_a_reason(text, reason):
    with pytest.raises(ValueError, match=reason):
        parse_times(text)


def test_stored_windows_are_shown_as_the_text_they_came_from():
    assert times_text(parse_times('0-6, 10:30-14, 22-24')) == '0-6, 10:30-14, 22-24'


def test_a_range_over_midnight_covers_both_days_and_overlaps_are_found():
    assert len(covered(parse_times('22-6'))) == 8 * 60
    with pytest.raises(ValueError, match='window_overlap'):
        covered(parse_times('22-6, 5-7'))


def test_the_maintainers_example_gives_the_same_eos_windows_as_the_time_pickers():
    """HT 17-21, NT 10-14, otherwise ST: typed as text or as the former time pickers, EOS gets the same."""
    before = {'module': 'modul3', 'st_ct': 8, 'ht_ct': 12, 'nt_ct': 2,
              'ht_windows': [{'start': '17:00', 'end': '21:00'}], 'nt_windows': [{'start': '10:00', 'end': '14:00'}]}
    typed = {**before, 'ht_windows': parse_times('17-21'), 'nt_windows': parse_times('10:00–14:00')}
    tariff = {'kind': 'fixed', 'price_ct': 31}
    assert grid_fee_patch({'tariff': tariff, 'grid_fee': typed}) == grid_fee_patch({'tariff': tariff, 'grid_fee': before})
    dynamic = {'kind': 'dynamic', 'fee_ct': 18, 'bidding_zone': 'DE-LU', 'vat_percent': 19}
    assert grid_fee_patch({'tariff': dynamic, 'grid_fee': typed})['fee_zones'] == [
        {'start': '10:00', 'fee_ct': 12}, {'start': '14:00', 'fee_ct': 18}, {'start': '17:00', 'fee_ct': 22},
        {'start': '21:00', 'fee_ct': 18}]
    windows = [{**row, 'price_ct': 20} for row in parse_times('22-6')]
    assert timed_zones({'kind': 'timed', 'default_ct': 30, 'windows': windows}) == [
        {'start': '06:00', 'price_ct': 30}, {'start': '22:00', 'price_ct': 20}]
