"""Independent polling for optional LAN readings and completed cloud events."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from aiophyn.errors import AuthenticationError, RequestError
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from . import jnap
from .const import DOMAIN, LOGGER
from .fixtures import summarize

PSI = UnitOfPressure.PSI
GPM = UnitOfVolumeFlowRate.GALLONS_PER_MINUTE
SECONDS = UnitOfTime.SECONDS
LOCAL_SENSORS = {
    "flow": ("Local flow rate", GPM, SensorDeviceClass.VOLUME_FLOW_RATE),
    "flow_state": ("Local flow state", None, None),
    "pressure": ("Local pressure", PSI, SensorDeviceClass.PRESSURE),
    "temperature": (
        "Local water temperature",
        UnitOfTemperature.FAHRENHEIT,
        SensorDeviceClass.TEMPERATURE,
    ),
    "total": ("Local total usage", UnitOfVolume.GALLONS, SensorDeviceClass.WATER),
    "pressure_average": ("Average pressure", PSI, SensorDeviceClass.PRESSURE),
    "normal_pressure_minimum": ("Normal pressure minimum", PSI, SensorDeviceClass.PRESSURE),
    "normal_pressure_maximum": ("Normal pressure maximum", PSI, SensorDeviceClass.PRESSURE),
    "offline_flow_threshold": ("Offline flow threshold", GPM, SensorDeviceClass.VOLUME_FLOW_RATE),
    "offline_flow_duration": ("Offline flow duration", SECONDS, SensorDeviceClass.DURATION),
    "valve_position": ("Local valve position", None, None),
    "valve_close_count": ("Valve close count", None, None),
    "active_alerts": ("Active alerts", None, None),
    "alert_state": ("Local alert state", None, None),
    "temperature_state": ("Temperature classification", None, None),
    "wifi_signal": (
        "Wi-Fi signal",
        SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        SensorDeviceClass.SIGNAL_STRENGTH,
    ),
    "uptime": ("Device uptime", SECONDS, SensorDeviceClass.DURATION),
}
LOCAL_FLAGS = {
    "connected": ("Local connection", BinarySensorDeviceClass.CONNECTIVITY),
    "abnormal_pressure": ("Abnormal pressure", BinarySensorDeviceClass.PROBLEM),
    "abnormal_flow": ("Abnormal flow", BinarySensorDeviceClass.PROBLEM),
    "offline_protection": ("Offline leak protection", None),
    "plumbing_check": ("Local plumbing check", BinarySensorDeviceClass.RUNNING),
}


class LocalCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, device, host: str):
        self.device = device
        self.model = device.model
        self.host = host
        super().__init__(
            device.coordinator.hass,
            LOGGER,
            name="Phyn LAN",
            config_entry=device.coordinator.config_entry,
            update_interval=timedelta(seconds=10),
            always_update=False,
        )

    async def _async_update_data(self):
        try:
            return await jnap.poll(self.host, self.device.id, self.model)
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as err:
            raise UpdateFailed("Cannot verify or read local Phyn") from err


class FixtureCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, device):
        self.device = device
        super().__init__(
            device.coordinator.hass,
            LOGGER,
            name="Phyn water events",
            config_entry=device.coordinator.config_entry,
            update_interval=timedelta(minutes=5),
            always_update=False,
        )

    async def _async_update_data(self):
        now = dt_util.now()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
        try:
            async with asyncio.timeout(12):
                rows = await self.device.coordinator.api_client.device.get_water_usage_events(
                    self.device.id, int(start.timestamp() * 1000), int(now.timestamp() * 1000)
                )
            return summarize(rows, now)
        except (AuthenticationError, RequestError, ValueError) as err:
            raise UpdateFailed("Cannot read Phyn fixture history") from err


class Reading(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, key: str, name: str):
        super().__init__(coordinator)
        device_id = coordinator.device.id
        self._attr_unique_id = f"{device_id}_{key}"
        self._attr_name = name
        self._attr_device_info = {"identifiers": {(DOMAIN, device_id)}}


class LocalSensor(Reading, SensorEntity):
    def __init__(self, coordinator, field):
        name, unit, device_class = LOCAL_SENSORS[field]
        super().__init__(coordinator, "jnap_" + field, name)
        self.field = field
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        if field == "total":
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        elif unit and field not in ("offline_flow_duration", "offline_flow_threshold"):
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_suggested_display_precision = 3 if field == "flow" else 2

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get(self.field)


class LocalFlag(Reading, BinarySensorEntity):
    def __init__(self, coordinator, field):
        name, device_class = LOCAL_FLAGS[field]
        super().__init__(coordinator, "jnap_" + field, name)
        self.field = field
        self._attr_device_class = device_class

    @property
    def available(self):
        return self.field == "connected" or super().available

    @property
    def is_on(self):
        if self.field == "connected":
            return self.coordinator.last_update_success and self.coordinator.data is not None
        return (self.coordinator.data or {}).get(self.field)


class LastFixture(Reading, SensorEntity):
    _attr_icon = "mdi:water-clock"

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("latest", {}).get("fixture")

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        return {**data.get("latest", {}), "recent_events": data.get("recent", [])}


class DailyFixtures(Reading, SensorEntity):
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_icon = "mdi:water-outline"

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("gallons")

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        return {k: data[k] for k in ("day", "event_count", "gallons_by_fixture") if k in data}


async def setup_telemetry(device, host: str | None):
    """A failed first read must not prevent the main integration from loading."""
    fixtures = FixtureCoordinator(device)
    device.entities.extend(
        [
            LastFixture(fixtures, "last_fixture", "Last fixture"),
            DailyFixtures(fixtures, "fixture_usage_today", "Fixture usage today"),
        ]
    )
    refreshes = [fixtures.async_refresh()]
    if host:
        local = LocalCoordinator(device, host)
        device.local_coordinator = local
        device.entities.extend(LocalSensor(local, key) for key in LOCAL_SENSORS)
        device.entities.extend(LocalFlag(local, key) for key in LOCAL_FLAGS)
        refreshes.append(local.async_refresh())
    await asyncio.gather(*refreshes)
