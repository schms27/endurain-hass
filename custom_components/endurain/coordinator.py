"""Data update coordinator for the Endurain integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    EndurainAuthError,
    EndurainClient,
    EndurainError,
    EndurainForbiddenError,
)
from .const import CONF_MAX_HEART_RATE, CONF_RESTING_HEART_RATE, DEFAULT_SCAN_INTERVAL, DOMAIN, SUMMARY_PERIODS
from .helpers import parse_timestamp
from .load import (
    DEFAULT_MAX_HR,
    DEFAULT_RESTING_HR,
    HISTORY_DAYS,
    TREND_DAYS,
    ActivityLoad,
    DayState,
    FitnessState,
    HeartRateProfile,
    activity_load,
    estimated_max_hr,
    fitness_series,
    fitness_state,
)

_LOGGER = logging.getLogger(__name__)

HEALTH_KINDS = ("steps", "weight", "sleep")

# Activity history for the training load: fetched completely once a day,
# otherwise only the newest page is merged in.
HISTORY_PAGE_SIZE = 50
HISTORY_MAX_PAGES = 20
RECENT_PAGE_SIZE = 20

type EndurainConfigEntry = ConfigEntry[EndurainCoordinator]


@dataclass
class EndurainData:
    """Snapshot of everything fetched in one update."""

    profile: dict[str, Any]
    summaries: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    latest_activity: dict[str, Any] | None = None
    health: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    # Sections the credential is not allowed to read (HTTP 403), e.g.
    # "summary:week", "latest_activity", "health:steps".
    forbidden: set[str] = field(default_factory=set)
    # When this snapshot was fetched; shown by the "Last update" sensor.
    fetched_at: datetime | None = None
    # Training load over the activity history, and the heart-rate limits used.
    load: FitnessState | None = None
    hr_profile: HeartRateProfile | None = None
    # Daily fitness, fatigue and form for the last TREND_DAYS days, oldest first.
    trend: list[DayState] = field(default_factory=list)


class EndurainCoordinator(DataUpdateCoordinator[EndurainData]):
    """Poll an Endurain instance for one user."""

    config_entry: EndurainConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: EndurainConfigEntry,
        client: EndurainClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self.client = client
        self._activities: dict[int, dict[str, Any]] = {}
        self._history_date: date | None = None
        # Options the last load calculation used; see __init__._async_entry_updated.
        self.applied_options: dict[str, Any] = dict(entry.options)

    async def _async_update_data(self) -> EndurainData:
        try:
            profile = await self.client.async_get_profile()
            data = EndurainData(profile=profile)

            sections: dict[str, Awaitable[dict[str, Any] | None]] = {
                f"summary:{period}": self.client.async_get_summary(period) for period in SUMMARY_PERIODS
            }
            sections["latest_activity"] = self.client.async_get_latest_activity(profile["id"])
            for kind in HEALTH_KINDS:
                sections[f"health:{kind}"] = self.client.async_get_latest_health_record(kind)
            sections["load"] = self._async_update_activities(profile["id"])

            results = await asyncio.gather(*sections.values(), return_exceptions=True)
        except EndurainAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EndurainError as err:
            raise UpdateFailed(str(err)) from err

        for key, result in zip(sections, results, strict=True):
            if isinstance(result, EndurainForbiddenError):
                data.forbidden.add(key)
                continue
            if isinstance(result, EndurainAuthError):
                raise ConfigEntryAuthFailed(str(result)) from result
            if isinstance(result, EndurainError):
                raise UpdateFailed(f"{key}: {result}") from result
            if isinstance(result, BaseException):
                raise result

            section, _, name = key.partition(":")
            if section == "summary":
                data.summaries[name] = result
            elif section == "health":
                data.health[name] = result
            elif section == "latest_activity":
                data.latest_activity = result

        if "load" not in data.forbidden:
            data.hr_profile = self._hr_profile(data)
            loads = self._activity_loads(data.hr_profile)
            today = dt_util.now().date()
            # Same window as the trend, so today's values equal its last day.
            data.load = fitness_state(loads, today, history_days=HISTORY_DAYS + TREND_DAYS - 1)
            data.trend = fitness_series(loads, today)

        data.fetched_at = dt_util.utcnow()
        return data

    async def _async_update_activities(self, user_id: int) -> None:
        """Refresh the cached activity history used for the training load."""
        today = dt_util.now().date()
        if self._history_date == today:
            for activity in await self.client.async_get_activities(user_id, page=1, num_records=RECENT_PAGE_SIZE):
                self._activities[activity["id"]] = activity
            return

        # Once a day, and at startup, fetch the whole window again so that
        # deleted and edited activities drop out of the cache.
        # The trend's oldest day needs its own warm-up of HISTORY_DAYS.
        cutoff = today - timedelta(days=HISTORY_DAYS + TREND_DAYS + 1)
        activities: dict[int, dict[str, Any]] = {}
        for page in range(1, HISTORY_MAX_PAGES + 1):
            batch = await self.client.async_get_activities(user_id, page=page, num_records=HISTORY_PAGE_SIZE)
            for activity in batch:
                activities[activity["id"]] = activity
            oldest = parse_timestamp(batch[-1].get("start_time")) if batch else None
            if len(batch) < HISTORY_PAGE_SIZE or oldest is None or oldest.date() < cutoff:
                break
        self._activities = activities
        self._history_date = today

    def _hr_profile(self, data: EndurainData) -> HeartRateProfile:
        """Return the heart-rate limits: options, then Endurain, then estimates."""
        options = self.config_entry.options
        self.applied_options = dict(options)
        profile = data.profile
        sleep = data.health.get("sleep") or {}
        max_hr = (
            options.get(CONF_MAX_HEART_RATE)
            or profile.get("max_heart_rate")
            or estimated_max_hr(profile.get("birthdate"), dt_util.now().date())
            or DEFAULT_MAX_HR
        )
        resting_hr = options.get(CONF_RESTING_HEART_RATE) or sleep.get("resting_heart_rate") or DEFAULT_RESTING_HR
        return HeartRateProfile(max_hr=int(max_hr), resting_hr=int(resting_hr), gender=profile.get("gender"))

    def _activity_loads(self, hr_profile: HeartRateProfile) -> list[ActivityLoad]:
        """Return the load of every cached activity."""
        loads = []
        for activity in self._activities.values():
            start = parse_timestamp(activity.get("start_time"))
            if start is None:
                continue
            load = activity_load(activity, hr_profile, dt_util.as_local(start).date())
            if load is not None:
                loads.append(load)
        return loads
