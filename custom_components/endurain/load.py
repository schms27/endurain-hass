"""Training load across sports: per-activity load and the fitness/fatigue model.

Every activity is reduced to a duration and an intensity, expressed as a
fraction of the heart-rate reserve (HRR). That fraction comes from, in order:

1. the average heart rate, if the activity has one (Karvonen: ``(HR - rest) /
   (max - rest)``);
2. the rate of perceived exertion, if the athlete entered one;
3. an estimate from the sport and, for cycling, running and walking, the
   average speed, converted from METs (Compendium of Physical Activities) to a
   fraction of the VO2 reserve, which tracks the HR reserve closely.

The load of an activity is Banister's TRIMP for that duration and intensity,
so all three sources share one scale. Daily loads feed the impulse-response
model: fitness is the 42-day and fatigue the 7-day exponentially weighted
average of daily load, form is fitness minus fatigue. The numbers are relative
units for following one athlete's trend, not values to compare between people.

The module has no Home Assistant dependencies.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import math
from typing import Any

FITNESS_DAYS = 42
FATIGUE_DAYS = 7
# Days of history needed before fitness is meaningful (four time constants).
HISTORY_DAYS = 4 * FITNESS_DAYS
# Days of daily values kept for trend charts.
TREND_DAYS = 90

METHOD_HEART_RATE = "heart_rate"
METHOD_RPE = "rpe"
METHOD_ESTIMATE = "estimate"

# Banister's weighting factor for TRIMP.
_TRIMP_FACTOR = {"male": 1.92, "female": 1.67}
_TRIMP_FACTOR_DEFAULT = 1.8

# Maximal aerobic capacity in METs used to turn an estimated MET value into a
# fraction of the VO2 reserve: 12 METs is about 42 ml/kg/min, a fit amateur.
VO2MAX_METS = 12.0

DEFAULT_RESTING_HR = 60
DEFAULT_MAX_HR = 190

# Activity type ids (see const.ACTIVITY_TYPES) by how speed maps to intensity.
_CYCLING = {4, 5, 6, 7, 27, 28, 29}
_RUNNING = {1, 2, 3, 34, 40}
_WALKING = {11, 31}

# METs for sports without a speed model (Compendium of Physical Activities,
# typical moderate effort). Types missing here use _DEFAULT_METS.
_FIXED_METS: dict[int, float] = {
    8: 7.0,  # lap swimming
    9: 7.0,  # open water swimming
    10: 6.0,  # workout
    12: 6.0,  # hike
    13: 7.0,  # rowing
    14: 2.5,  # yoga
    15: 5.3,  # alpine ski
    16: 9.0,  # nordic ski
    17: 5.3,  # snowboard
    18: 1.5,  # transition
    19: 5.0,  # strength training
    20: 8.0,  # crossfit
    21: 7.0,  # tennis
    22: 4.0,  # table tennis
    23: 5.5,  # badminton
    24: 7.3,  # squash
    25: 7.0,  # racquetball
    26: 6.0,  # pickleball
    30: 5.0,  # windsurf
    32: 6.0,  # stand up paddling
    33: 3.0,  # surf
    35: 4.0,  # e-bike ride
    36: 5.0,  # e-mountain bike ride
    37: 7.0,  # ice skate
    38: 7.0,  # soccer
    39: 6.0,  # padel
    41: 6.0,  # cardio training
    42: 5.0,  # kayaking
    43: 3.0,  # sailing
    44: 5.3,  # snow shoeing
    45: 7.5,  # inline skating
    46: 8.0,  # HIIT
    47: 11.0,  # jump rope
}
_DEFAULT_METS = 5.0


@dataclass(frozen=True)
class HeartRateProfile:
    """The athlete's heart-rate limits and sex, for Karvonen and TRIMP."""

    max_hr: int = DEFAULT_MAX_HR
    resting_hr: int = DEFAULT_RESTING_HR
    gender: str | None = None


@dataclass(frozen=True)
class ActivityLoad:
    """Load of one activity."""

    day: date
    load: float
    intensity: float
    method: str


@dataclass
class FitnessState:
    """Result of the impulse-response model for the current day."""

    fitness: float
    fatigue: float
    form: float
    load_today: float
    load_7_days: float
    activities: int
    methods: dict[str, int] = field(default_factory=dict)


def _cycling_mets(kmh: float) -> float:
    # Compendium codes 01010-01070, road cycling by speed.
    for limit, mets in ((16, 4.0), (19, 6.8), (22, 8.0), (25.5, 10.0), (30, 12.0)):
        if kmh < limit:
            return mets
    return 15.8


def _running_mets(kmh: float) -> float:
    # About one MET per km/h across the Compendium's running speeds.
    return min(max(kmh, 6.0), 23.0)


def _walking_mets(kmh: float) -> float:
    for limit, mets in ((3.2, 2.0), (4.0, 2.8), (5.6, 3.5), (6.4, 5.0), (7.2, 6.3)):
        if kmh < limit:
            return mets
    return 8.0


def estimate_mets(activity: dict[str, Any]) -> float:
    """Return the estimated METs of an activity from its type and speed."""
    activity_type = activity.get("activity_type")
    speed = activity.get("average_speed")  # m/s
    kmh = speed * 3.6 if isinstance(speed, (int, float)) and speed > 0 else None
    if activity_type in _CYCLING and kmh is not None:
        return _cycling_mets(kmh)
    if activity_type in _RUNNING and kmh is not None:
        return _running_mets(kmh)
    if activity_type in _WALKING and kmh is not None:
        return _walking_mets(kmh)
    if activity_type in _CYCLING:
        return 8.0
    if activity_type in _RUNNING:
        return 10.0
    if activity_type in _WALKING:
        return 3.5
    return _FIXED_METS.get(activity_type, _DEFAULT_METS)


def intensity(activity: dict[str, Any], hr_profile: HeartRateProfile) -> tuple[float, str]:
    """Return the intensity as a heart-rate reserve fraction and its source."""
    reserve = hr_profile.max_hr - hr_profile.resting_hr
    average_hr = activity.get("average_hr")
    if isinstance(average_hr, (int, float)) and average_hr > 0 and reserve > 0:
        return _clamp((average_hr - hr_profile.resting_hr) / reserve), METHOD_HEART_RATE

    rpe = activity.get("workout_rpe")
    if isinstance(rpe, (int, float)) and rpe > 0:
        # Endurain stores RPE as 10-100 (Borg CR10 times ten). On the CR10 scale
        # 1 is very light (about 35 % HRR) and 10 is maximal.
        return _clamp(0.30 + 0.06 * rpe / 10), METHOD_RPE

    mets = estimate_mets(activity)
    return _clamp((mets - 1) / (VO2MAX_METS - 1)), METHOD_ESTIMATE


def trimp(minutes: float, hrr: float, gender: str | None = None) -> float:
    """Return Banister's TRIMP for a duration and heart-rate reserve fraction."""
    factor = _TRIMP_FACTOR.get((gender or "").lower(), _TRIMP_FACTOR_DEFAULT)
    return minutes * hrr * 0.64 * math.exp(factor * hrr)


def activity_load(
    activity: dict[str, Any],
    hr_profile: HeartRateProfile,
    day: date,
) -> ActivityLoad | None:
    """Return the load of one activity, or None if it has no duration."""
    seconds = activity.get("total_timer_time") or activity.get("total_elapsed_time")
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return None
    hrr, method = intensity(activity, hr_profile)
    return ActivityLoad(day=day, load=trimp(seconds / 60, hrr, hr_profile.gender), intensity=hrr, method=method)


def fitness_state(loads: Iterable[ActivityLoad], today: date, history_days: int = HISTORY_DAYS) -> FitnessState:
    """Run the impulse-response model over the history up to and including today."""
    start = today - timedelta(days=history_days)
    loads = [item for item in loads if start <= item.day <= today]
    daily: dict[date, float] = {}
    methods: dict[str, int] = {}
    for item in loads:
        daily[item.day] = daily.get(item.day, 0.0) + item.load
        methods[item.method] = methods.get(item.method, 0) + 1

    fitness = fatigue = 0.0
    day = start
    while day <= today:
        load = daily.get(day, 0.0)
        fitness += (load - fitness) / FITNESS_DAYS
        fatigue += (load - fatigue) / FATIGUE_DAYS
        day += timedelta(days=1)

    week_start = today - timedelta(days=6)
    return FitnessState(
        fitness=fitness,
        fatigue=fatigue,
        form=fitness - fatigue,
        load_today=daily.get(today, 0.0),
        load_7_days=sum(load for d, load in daily.items() if week_start <= d),
        activities=len(loads),
        methods=methods,
    )


@dataclass(frozen=True)
class DayState:
    """Fitness, fatigue and form at the end of one day."""

    day: date
    fitness: float
    fatigue: float
    form: float


def fitness_series(
    loads: Iterable[ActivityLoad],
    today: date,
    days: int = TREND_DAYS,
    history_days: int = HISTORY_DAYS,
) -> list[DayState]:
    """Return the model's values for each of the last ``days`` days.

    Every day gets ``history_days`` of warm-up before it, so the oldest value
    of the series is as settled as today's.
    """
    first = today - timedelta(days=days - 1)
    start = first - timedelta(days=history_days)
    daily: dict[date, float] = {}
    for item in loads:
        if start <= item.day <= today:
            daily[item.day] = daily.get(item.day, 0.0) + item.load

    series: list[DayState] = []
    fitness = fatigue = 0.0
    day = start
    while day <= today:
        load = daily.get(day, 0.0)
        fitness += (load - fitness) / FITNESS_DAYS
        fatigue += (load - fatigue) / FATIGUE_DAYS
        if day >= first:
            series.append(DayState(day=day, fitness=fitness, fatigue=fatigue, form=fitness - fatigue))
        day += timedelta(days=1)
    return series


def estimated_max_hr(birthdate: str | None, today: date) -> int | None:
    """Return Tanaka's age-predicted maximum heart rate, 208 - 0.7 x age."""
    if not birthdate:
        return None
    try:
        born = datetime.fromisoformat(birthdate).date()
    except ValueError:
        return None
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    if not 10 <= age <= 100:
        return None
    return round(208 - 0.7 * age)


def _clamp(value: float) -> float:
    return min(max(value, 0.0), 1.0)
