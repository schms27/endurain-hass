"""Tests for the training load sensors and their options."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.endurain.const import CONF_MAX_HEART_RATE, CONF_RESTING_HEART_RATE
from custom_components.endurain.load import FATIGUE_DAYS, FITNESS_DAYS, METHOD_HEART_RATE, TREND_DAYS, trimp

from .conftest import ACTIVITY, USER_ID, mock_data_endpoints

# The sleep record in conftest has a resting heart rate of 48 and the profile
# no maximum or birthdate, so the default maximum of 190 applies.
RESTING_HR = 48
DEFAULT_MAX_HR = 190


def _today_ride() -> dict[str, Any]:
    start = dt_util.now().replace(tzinfo=None, microsecond=0, hour=7, minute=0, second=0)
    return {**ACTIVITY, "id": 50, "activity_type": 4, "start_time": start.isoformat(), "average_hr": 150}


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_load_sensors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, api_key_entry: MockConfigEntry
) -> None:
    """An activity today shows up in fitness, fatigue, form and the 7-day load."""
    ride = _today_ride()
    mock_data_endpoints(aioclient_mock, activity=ride)
    await _setup(hass, api_key_entry)

    load = trimp(ride["total_timer_time"] / 60, (150 - RESTING_HR) / (DEFAULT_MAX_HR - RESTING_HR))
    fitness = hass.states.get("sensor.jane_runner_fitness")
    assert float(fitness.state) == pytest.approx(load / FITNESS_DAYS, abs=0.01)
    assert float(hass.states.get("sensor.jane_runner_fatigue").state) == pytest.approx(load / FATIGUE_DAYS, abs=0.01)
    assert float(hass.states.get("sensor.jane_runner_form").state) < 0
    assert float(hass.states.get("sensor.jane_runner_training_load_7_days").state) == pytest.approx(load, abs=0.01)

    assert fitness.attributes["methods"] == {METHOD_HEART_RATE: 1}
    assert fitness.attributes["activities"] == 1
    assert fitness.attributes["max_heart_rate"] == DEFAULT_MAX_HR
    assert fitness.attributes["resting_heart_rate"] == RESTING_HR
    assert fitness.attributes["state_class"] == "measurement"


async def test_options_set_heart_rate_limits(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, api_key_entry: MockConfigEntry
) -> None:
    """Heart-rate options override the defaults and recalculate the load."""
    mock_data_endpoints(aioclient_mock, activity=_today_ride())
    await _setup(hass, api_key_entry)
    before = float(hass.states.get("sensor.jane_runner_fitness").state)

    result = await hass.config_entries.options.async_init(api_key_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_MAX_HEART_RATE: 170, CONF_RESTING_HEART_RATE: 60}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert api_key_entry.options == {CONF_MAX_HEART_RATE: 170, CONF_RESTING_HEART_RATE: 60}
    await hass.async_block_till_done()

    fitness = hass.states.get("sensor.jane_runner_fitness")
    assert fitness.attributes["max_heart_rate"] == 170
    assert fitness.attributes["resting_heart_rate"] == 60
    # 150 bpm is a larger share of a smaller reserve: more load
    assert float(fitness.state) > before


async def test_options_can_be_left_empty(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, api_key_entry: MockConfigEntry
) -> None:
    """Empty fields store no option, so the defaults stay in use."""
    mock_data_endpoints(aioclient_mock)
    await _setup(hass, api_key_entry)

    result = await hass.config_entries.options.async_init(api_key_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert api_key_entry.options == {}


async def test_load_skipped_without_activity_access(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, api_key_entry: MockConfigEntry
) -> None:
    """Without activities:read there is no training load."""
    paths = tuple(f"/activities/user/{USER_ID}/page_number/1/num_records/{n}" for n in (1, 20, 50))
    mock_data_endpoints(aioclient_mock, forbidden=paths)
    await _setup(hass, api_key_entry)

    assert hass.states.get("sensor.jane_runner_fitness") is None
    assert hass.states.get("sensor.jane_runner_this_week_distance") is not None


async def test_history_attribute(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, api_key_entry: MockConfigEntry
) -> None:
    """The Fitness sensor carries 90 daily values, ending with today's."""
    mock_data_endpoints(aioclient_mock, activity=_today_ride())
    await _setup(hass, api_key_entry)

    fitness = hass.states.get("sensor.jane_runner_fitness")
    history = fitness.attributes["history"]
    assert len(history["fitness"]) == len(history["fatigue"]) == len(history["form"]) == TREND_DAYS
    assert history["start"] == (dt_util.now().date() - timedelta(days=TREND_DAYS - 1)).isoformat()
    assert history["fitness"][-1] == pytest.approx(float(fitness.state), abs=0.1)
    assert history["fitness"][0] == 0
