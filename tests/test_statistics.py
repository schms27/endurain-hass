"""Tests for importing the training load trend into long-term statistics."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.endurain.load import TREND_DAYS

from .conftest import ACTIVITY, mock_data_endpoints


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock: Recorder, enable_custom_integrations: None) -> None:
    """Start the recorder before Home Assistant, then enable the integration."""


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_trend_imported_into_statistics(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_key_entry: MockConfigEntry,
) -> None:
    """Past days of the trend land in long-term statistics, one row a day."""
    ten_days_ago = dt_util.now().replace(tzinfo=None, microsecond=0, hour=7, minute=0, second=0) - timedelta(days=10)
    mock_data_endpoints(
        aioclient_mock, activity={**ACTIVITY, "id": 50, "average_hr": 150, "start_time": ten_days_ago.isoformat()}
    )
    await _setup(hass, api_key_entry)
    await async_wait_recording_done(hass)

    start = dt_util.now() - timedelta(days=TREND_DAYS + 1)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        None,
        {"sensor.jane_runner_fitness"},
        "hour",
        None,
        {"mean"},
    )
    rows = stats["sensor.jane_runner_fitness"]
    assert len(rows) == TREND_DAYS - 1  # every day but today
    means = [row["mean"] for row in rows]
    assert means[0] == 0
    assert max(means) > 0  # the ride ten days ago
