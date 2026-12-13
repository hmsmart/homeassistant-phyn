"""Read-only local telemetry and completed cloud fixture events."""

import asyncio
from datetime import datetime
import json
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from aiophyn.errors import RequestError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.phyn import jnap
from custom_components.phyn.config_flow import PhynOptionsFlow
from custom_components.phyn.devices.pp import PhynPlusDevice
from custom_components.phyn.fixtures import classify, summarize
from custom_components.phyn.telemetry import setup_telemetry, LOCAL_SENSORS, LOCAL_FLAGS

NOW = datetime(2026, 11, 1, 18, tzinfo=ZoneInfo("America/New_York"))
MIDNIGHT = int(NOW.replace(hour=0).timestamp() * 1000)
HOST = "192.168.1.77"
DEVICE = "AA11BB22CC33"


def event(stop, gallons=1.25):
    return {
        "open_edge_timestamp": stop - 10000,
        "close_edge_timestamp": stop,
        "total_flow": gallons,
        "flow_rate": 7.5,
        "latest_suggested_fixtures_result": {
            "suggested_fixtures": [
                {"fixture_name": "Sink", "fixture_id": 7, "confidence_score": 0},
                {"fixture_name": "Shower Only", "fixture_id": 9, "confidence_score": 0.882654},
            ]
        },
    }


def test_daily_grouping_and_history():
    yesterday = event(MIDNIGHT - 1000)
    prior = event(MIDNIGHT + 6000)
    last = event(MIDNIGHT + 10000)
    last["latest_user_feedback"] = {"fixture_id": 7}
    data = summarize(
        [
            prior,
            yesterday,
            last,
            last,
            {},
            event(MIDNIGHT, -1),
            event(MIDNIGHT + 2000, float("nan")),
            {"close_edge_timestamp": None},
        ],
        NOW,
    )
    assert data["latest"]["fixture"] == "Sink"
    assert data["latest"]["source"] == "user"
    assert data["latest"]["confidence"] is None
    assert data["recent"][1]["confidence"] == 0.8827
    assert data["recent"][1]["duration_s"] == 10
    assert len(data["recent"]) == 3
    assert data["gallons"] == 2.5
    assert data["event_count"] == 2
    assert data["gallons_by_fixture"] == {"Sink": 1.25, "Shower Only": 1.25}
    assert summarize([yesterday], NOW)["gallons"] == 0
    assert summarize([], NOW)["latest"] == {}
    assert len(summarize([event(MIDNIGHT + i) for i in range(30)], NOW)["recent"]) == 10


def test_fixture_feedback_unknown_and_bad_confidence():
    assert classify({"latest_user_feedback": {"fixture_name": "Upstairs sink"}}) == (
        "Upstairs sink",
        "user",
        None,
    )
    for score in (None, True, 0, 2, "0.5", float("nan")):
        row = event(MIDNIGHT)
        row["latest_suggested_fixtures_result"]["suggested_fixtures"][1]["confidence_score"] = score
        assert classify(row) == ("Unclassified", "unknown", None)


def test_filter_unset_noise_and_controller_disagreement():
    data = jnap.telemetry(
        {
            "system": {"secret": "hidden"},
            "stats": {"wifi_sta_rssi": -60},
            "product": {
                "ml_oor_temperature_state": "<unset>",
                "sensor_flow": -0.00035,
                "sensor_flow_state": "off",
                "sensor_pressure_1": 45.6,
                "ml_oor_pressure_state_normal_min": 34.5,
                "ml_oor_pressure_state": 0,
                "ml_oor_flow_state": 2,
                "ml_offline_leak_detector_flow_dur_ms": 180000,
                "ml_offline_leak_detector_enabled": True,
                "sov_state_str": "opened",
                "sov_pic_state_str": "closed",
            },
        }
    )
    assert "hidden" not in json.dumps(data)
    assert data.get("temperature_state") is None and data.get("valve_position") is None
    assert data["flow"] == 0 and data["pressure"] == 45.6 and data["normal_pressure_minimum"] == 34.5
    assert data["abnormal_pressure"] is False and data["abnormal_flow"] is True
    assert data["offline_protection"] is True and data["offline_flow_duration"] == 180
    with pytest.raises(ValueError):
        jnap.telemetry({"product": {"sensor_flow": "<unset>"}})


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "8.8.8.8", "host.local", "169.254.169.254", "10.1.1.1:443", "192.168.1.4\r\nx"]
)
def test_restrict_address(host):
    with pytest.raises(ValueError):
        jnap.local_address(host)


async def test_frames_and_identity():
    reader = asyncio.StreamReader()
    body = b'{"result":"OK","output":{"test":2}}'
    reader.feed_data(
        b"HTTP/1.1 200 OK\r\nDebug line\r\nContent-Length: "
        + str(len(body)).encode()
        + b"\r\n\r\n"
        + body
        + b"HTTP/1.1 200 OK"
    )
    assert await jnap._response(reader) == {"test": 2}
    assert await reader.readexactly(4) == b"HTTP"
    with patch.object(jnap, "_read", new_callable=AsyncMock) as read:
        read.return_value = {"deviceID": "00:11:22:33:44:55", "productCode": "PP1"}
        with pytest.raises(ValueError, match="mismatch"):
            await jnap.poll(HOST, DEVICE, "PP1")
        read.assert_awaited_once_with(HOST, "core/GetDeviceInfo")
        read.side_effect = [
            {"deviceID": "aa:11:bb:22:cc:33", "productCode": "PP1"},
            {"product": {"sensor_pressure_1": 42}},
        ]
        assert (await jnap.poll(HOST, DEVICE, "PP1"))["pressure"] == 42
        assert read.await_args.args[1] == "attribute/get"
    with pytest.raises(ValueError):
        await jnap._read(HOST, "write")


@pytest.mark.parametrize("length", ["-1", "1000000", "abc", "5\r\nContent-Length: 2"])
async def test_invalid_length(length):
    reader = asyncio.StreamReader()
    reader.feed_data(f"HTTP/1.1 200 OK\r\nContent-Length: {length}\r\n\r\n".encode())
    with pytest.raises(ValueError):
        await jnap._response(reader)


async def test_independent_coordinators(hass):
    from homeassistant.util import dt as dt_util

    entry = MockConfigEntry(domain="phyn")
    entry.add_to_hass(hass)
    coord = MagicMock(hass=hass, config_entry=entry)
    coord.api_client.device.get_water_usage_events = AsyncMock(
        return_value=[event(int(dt_util.now().timestamp() * 1000) - 1000)]
    )
    device = PhynPlusDevice(coord, "home", DEVICE, "PP1")
    device._device_state.update(online_status={"v": "online"}, pressure={"v": 42})
    original = len(device.entities)
    with patch.object(jnap, "poll", new_callable=AsyncMock) as poll:
        poll.return_value = {"pressure": 44.1, "flow_state": "low", "flow": 0.5, "temperature": 65.1}
        await setup_telemetry(device, HOST)
        by_id = {e.unique_id.removeprefix(DEVICE + "_"): e for e in device.entities}
        assert len(by_id) == original + len(LOCAL_SENSORS) + len(LOCAL_FLAGS) + 2
        assert by_id["last_fixture"].native_value == "Shower Only"
        assert by_id["jnap_connected"].is_on
        assert by_id["pressure"].native_value == 44.1
        await device.on_device_update(DEVICE, {"sensor_data": {"pressure": {"v": 43.1}}})
        assert by_id["pressure"].native_value == 43.1
        assert by_id["current_flow_rate"].native_value == 0.5
        device._mqtt_seen["pressure"] -= 16
        assert by_id["pressure"].native_value == 44.1
        coord.api_client.device.get_water_usage_events.side_effect = RequestError()
        await by_id["last_fixture"].coordinator.async_refresh()
        assert not by_id["last_fixture"].available and by_id["jnap_pressure"].available
        device._device_state["online_status"]["v"] = "offline"
        assert by_id["pressure"].available and not by_id["shutoff_valve"].available
        poll.side_effect = TimeoutError
        await device.local_coordinator.async_refresh()
        assert not by_id["jnap_connected"].is_on and by_id["jnap_connected"].available
        assert not by_id["jnap_pressure"].available and not by_id["pressure"].available
        device._device_state["online_status"]["v"] = "online"
        assert by_id["pressure"].native_value == 43.1
        poll.side_effect = None
        await device.local_coordinator.async_refresh()
        assert by_id["jnap_connected"].is_on


async def test_options_identity_and_disable(hass):
    entry = MockConfigEntry(domain="phyn", data={"device_ids": [DEVICE]})
    entry.add_to_hass(hass)
    flow = PhynOptionsFlow()
    flow.hass = hass
    flow.handler = entry.entry_id
    with patch.object(jnap, "identify", new_callable=AsyncMock) as identify:
        identify.return_value = ("001122334455", "PP2")
        result = await flow.async_step_init({"local_host": HOST})
        assert result["errors"] == {"local_host": "wrong_device"}
        identify.return_value = (DEVICE.lower(), "PP1")
        result = await flow.async_step_init({"local_host": HOST, "excluded_alert_types": ["battery"]})
        assert result["data"] == {
            "local_host": HOST,
            "local_device": DEVICE,
            "excluded_alert_types": ["battery"],
        }
        assert (await flow.async_step_init({"local_host": ""}))["data"] == {"excluded_alert_types": []}
