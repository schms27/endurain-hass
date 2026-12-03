"""Tests for the training load model."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from custom_components.endurain.load import (
    FATIGUE_DAYS,
    FITNESS_DAYS,
    HISTORY_DAYS,
    METHOD_ESTIMATE,
    METHOD_HEART_RATE,
    METHOD_RPE,
    ActivityLoad,
    HeartRateProfile,
    activity_load,
    estimate_mets,
    estimated_max_hr,
    fitness_series,
    fitness_state,
    intensity,
    trimp,
)

PROFILE = HeartRateProfile(max_hr=190, resting_hr=50, gender="male")
TODAY = date(2026, 12, 3)


def test_intensity_prefers_heart_rate_then_rpe_then_estimate() -> None:
    """Heart rate wins over RPE, RPE over the speed estimate."""
    ride = {"activity_type": 4, "average_speed": 25 / 3.6, "average_hr": 155, "workout_rpe": 30}
    hrr, method = intensity(ride, PROFILE)
    assert method == METHOD_HEART_RATE
    assert hrr == pytest.approx((155 - 50) / 140)

    hrr, method = intensity({**ride, "average_hr": None}, PROFILE)
    assert method == METHOD_RPE
    assert hrr == pytest.approx(0.48)

    hrr, method = intensity({**ride, "average_hr": None, "workout_rpe": None}, PROFILE)
    assert method == METHOD_ESTIMATE
    assert hrr == pytest.approx((10.0 - 1) / 11)  # 25 km/h is 10 METs


def test_speed_raises_the_estimate() -> None:
    """A faster ride or run is harder; types without a speed model use a table."""
    slow = estimate_mets({"activity_type": 4, "average_speed": 15 / 3.6})
    fast = estimate_mets({"activity_type": 4, "average_speed": 28 / 3.6})
    assert slow < fast
    assert estimate_mets({"activity_type": 1, "average_speed": 12 / 3.6}) == pytest.approx(12.0)
    assert estimate_mets({"activity_type": 14}) == 2.5  # yoga
    assert estimate_mets({"activity_type": 999}) == 5.0  # unknown type
    # an e-bike is easy whatever the speed
    assert estimate_mets({"activity_type": 35, "average_speed": 30 / 3.6}) == 4.0


def test_trimp_grows_with_duration_and_intensity() -> None:
    """TRIMP is linear in time and grows faster than linearly in intensity."""
    assert trimp(60, 0.6) == pytest.approx(2 * trimp(30, 0.6))
    assert trimp(60, 0.8) > 1.5 * trimp(60, 0.6)
    assert trimp(60, 0.7, "female") < trimp(60, 0.7, "male")


def test_activity_without_duration_has_no_load() -> None:
    """Activities without a timer are skipped."""
    assert activity_load({"activity_type": 4}, PROFILE, TODAY) is None
    load = activity_load({"activity_type": 4, "total_timer_time": 3600}, PROFILE, TODAY)
    assert load is not None
    assert load.load > 0


def test_fitness_model() -> None:
    """Fitness builds slowly, fatigue fast; form turns negative after a hard week."""
    steady = [ActivityLoad(TODAY - timedelta(days=d), 50.0, 0.6, METHOD_ESTIMATE) for d in range(0, 168, 2)]
    state = fitness_state(steady, TODAY)
    # after four time constants of 25 per day on average, both settle near 25
    assert state.fitness == pytest.approx(25, abs=3)
    assert state.fatigue == pytest.approx(25, abs=6)
    assert state.methods == {METHOD_ESTIMATE: len(steady)}

    hard_week = steady + [ActivityLoad(TODAY - timedelta(days=d), 150.0, 0.8, METHOD_HEART_RATE) for d in range(7)]
    hard = fitness_state(hard_week, TODAY)
    assert hard.fatigue > hard.fitness
    assert hard.form < 0
    assert hard.load_7_days > state.load_7_days
    assert hard.methods[METHOD_HEART_RATE] == 7

    # activities outside the history window do not count
    old = [ActivityLoad(TODAY - timedelta(days=400), 500.0, 0.9, METHOD_RPE)]
    assert fitness_state(old, TODAY).fitness == 0
    assert fitness_state(old, TODAY).activities == 0


def test_single_activity_decay() -> None:
    """One activity's effect decays with the model's time constants."""
    state = fitness_state([ActivityLoad(TODAY, 100.0, 0.7, METHOD_ESTIMATE)], TODAY)
    assert state.fitness == pytest.approx(100 / FITNESS_DAYS)
    assert state.fatigue == pytest.approx(100 / FATIGUE_DAYS)
    assert state.load_today == 100


def test_estimated_max_hr() -> None:
    """Tanaka's formula from the birthdate; nonsense gives None."""
    assert estimated_max_hr("1979-06-15", TODAY) == round(208 - 0.7 * 47)
    assert estimated_max_hr(None, TODAY) is None
    assert estimated_max_hr("not a date", TODAY) is None
    assert estimated_max_hr("2025-01-01", TODAY) is None


def test_fitness_series() -> None:
    """The series covers the last days and ends with today's state."""
    loads = [ActivityLoad(TODAY - timedelta(days=d), 60.0, 0.6, METHOD_ESTIMATE) for d in range(0, 300, 3)]
    series = fitness_series(loads, TODAY, days=90)
    assert len(series) == 90
    assert series[0].day == TODAY - timedelta(days=89)
    assert series[-1].day == TODAY

    state = fitness_state(loads, TODAY, history_days=HISTORY_DAYS + 89)
    assert series[-1].fitness == pytest.approx(state.fitness)
    assert series[-1].form == pytest.approx(state.form)
    # each day has its own warm-up, so the oldest value is settled too
    assert series[0].fitness == pytest.approx(20, abs=3)
