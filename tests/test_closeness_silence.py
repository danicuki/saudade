"""Today's closeness: a year's half-life and a long silence, as preferences."""

from datetime import date

import pytest

from contacts import closeness, paths, settings


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CONFIG", tmp_path / "config.json")
    settings.reset_cache()
    yield
    settings.reset_cache()


NOW = date(2026, 12, 1).toordinal()


def _days(first: int, last: int, every: int) -> tuple[list[int], list[float]]:
    ordinals = list(range(NOW - first, NOW - last + 1, every))
    return ordinals, [1.0] * len(ordinals)


def test_a_partner_of_years_ago_falls_below_someone_from_this_year():
    partner = _days(first=10 * 365, last=3 * 365 + 90, every=3)     # every third day for 6 years, silent for 3
    friend = _days(first=300, last=10, every=15)                    # twice a month this year
    assert closeness._faded(*partner, NOW) < closeness._faded(*friend, NOW)
    # Without the silence (and with the old two-year half-life) the partner stayed far ahead.
    settings.save({"closeness_half_life_months": 24, "closeness_silence_after_months": 120})
    assert closeness._faded(*partner, NOW) > 3 * closeness._faded(*friend, NOW)


def test_silence_costs_nothing_for_a_year_then_halves_every_six_months():
    assert closeness.silence(30) == 1.0
    assert closeness.silence(365) == 1.0
    month = closeness.DAYS_PER_MONTH
    assert closeness.silence(18 * month) == pytest.approx(0.5)
    assert closeness.silence(24 * month) == pytest.approx(0.25)
    settings.save({"closeness_silence_after_months": 24, "closeness_silence_half_months": 12})
    assert closeness.silence(400) == 1.0
    assert closeness.silence(24 * closeness.DAYS_PER_MONTH + 365.25) == pytest.approx(0.5)


def test_the_half_life_is_a_preference():
    one_day = ([NOW - 365], [1.0])
    assert closeness._faded(*one_day, NOW) == pytest.approx(0.5, rel=0.01)
    settings.save({"closeness_half_life_months": 24})
    assert closeness._faded(*one_day, NOW) == pytest.approx(0.5 ** 0.5, rel=0.01)
