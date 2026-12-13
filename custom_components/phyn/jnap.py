"""Read-only Phyn Plus LAN telemetry. Never return the raw system section."""

from __future__ import annotations

import asyncio
import base64
from ipaddress import IPv4Address, IPv4Network
import json
import re
from typing import Any

PRIVATE = tuple(IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
MAX_BODY = 256 * 1024


def local_address(host: str) -> str:
    """Only send the fixed device login directly to a private IPv4 address."""
    ip = IPv4Address(host.strip())
    if not any(ip in network for network in PRIVATE):
        raise ValueError("Expected private IPv4 address")
    return str(ip)


async def _response(reader: asyncio.StreamReader) -> dict:
    """PP firmware can insert a debug header and append a second response."""
    header = await reader.readuntil(b"\r\n\r\n")
    status, *lines = header.split(b"\r\n")
    if status.split()[1:2] != [b"200"]:
        raise ValueError("JNAP request failed")
    lengths = [
        line.split(b":", 1)[1].strip() for line in lines if line.lower().startswith(b"content-length:")
    ]
    if len(lengths) != 1 or not lengths[0].isdigit() or not 0 < int(lengths[0]) <= MAX_BODY:
        raise ValueError("Invalid JNAP length")
    payload = json.loads(await reader.readexactly(int(lengths[0])))
    if not isinstance(payload, dict) or payload.get("result") != "OK":
        raise ValueError("Invalid JNAP result")
    output = payload.get("output", payload)
    if not isinstance(output, dict):
        raise ValueError("Invalid JNAP output")
    return output


async def _read(host: str, action: str) -> dict:
    if action not in ("core/GetDeviceInfo", "attribute/get"):
        raise ValueError("Unsupported JNAP operation")
    host = local_address(host)
    reader, writer = await asyncio.open_connection(host, 80, limit=16384)
    try:
        login = base64.b64encode(b"admin:admin").decode("ascii")
        writer.write(
            (
                f"POST /JNAP/ HTTP/1.1\r\nHost: {host}\r\n"
                f"X-JNAP-Action: http://phyn.com/jnap/{action}\r\n"
                f"X-JNAP-Authorization: Basic {login}\r\n"
                "Content-Type: application/json\r\nConnection: close\r\n"
                "Content-Length: 2\r\n\r\n{}"
            ).encode("ascii")
        )
        await writer.drain()
        return await _response(reader)
    finally:
        writer.close()
        await writer.wait_closed()


def normalize_mac(value: str) -> str:
    return value.replace(":", "").replace("-", "").lower()


async def identify(host: str) -> tuple[str, str]:
    info = await _read(host, "core/GetDeviceInfo")
    mac = normalize_mac(str(info.get("deviceID")))
    if not re.fullmatch("[a-f0-9]{12}", mac) or info.get("productCode") not in ("PP1", "PP2"):
        raise ValueError("Expected a Phyn Plus")
    return mac, str(info["productCode"])


def number(value: Any) -> float | None:
    if type(value) in (float, int) and -1e100 < value < 1e100:
        return float(value)
    return None


def telemetry(payload: dict) -> dict[str, Any]:
    """Allowlist typed fields. PP1 returns a literal <unset> for some states."""
    p = payload.get("product")
    stats = payload.get("stats", {})
    if not isinstance(p, dict) or not isinstance(stats, dict):
        raise ValueError("Invalid Phyn telemetry")
    values: dict[str, Any] = {}
    for key, field in {
        "pressure": "sensor_pressure_1",
        "temperature": "sensor_temperature_1",
        "flow": "sensor_flow",
        "total": "consumption_total",
        "pressure_average": "ml_oor_pressure_win_average",
        "normal_pressure_minimum": "ml_oor_pressure_state_normal_min",
        "normal_pressure_maximum": "ml_oor_pressure_state_normal_max",
        "valve_close_count": "sov_close_count",
        "active_alerts": "alert_notifier_fp_active_alerts",
        "offline_flow_threshold": "ml_offline_leak_detector_flow_th",
    }.items():
        values[key] = number(p.get(field))
    if all(values[k] is None for k in ("flow", "pressure", "temperature", "total")):
        raise ValueError("Missing Phyn readings")
    duration = number(p.get("ml_offline_leak_detector_flow_dur_ms"))
    values["offline_flow_duration"] = duration / 1000 if duration is not None else None
    values["wifi_signal"] = number(stats.get("wifi_sta_rssi"))
    values["uptime"] = number(stats.get("device_up_time_sec"))
    state = p.get("sensor_flow_state")
    if state in ("off", "low", "med", "medium", "high"):
        values["flow_state"] = state
    if state == "off" and values["flow"] is not None and abs(values["flow"]) < 0.01:
        values["flow"] = 0.0
    valve = p.get("sov_state_str")
    if (
        valve in ("opened", "closed", "opening", "closing")
        and p.get("sov_pic_state_str", valve) == valve
    ):
        values["valve_position"] = valve
    for key, attr in (
        ("abnormal_pressure", "ml_oor_pressure_state"),
        ("abnormal_flow", "ml_oor_flow_state"),
    ):
        flag = number(p.get(attr))
        values[key] = flag != 0 if flag is not None else None
    for key, attr in (
        ("offline_protection", "ml_offline_leak_detector_enabled"),
        ("plumbing_check", "sov_plumbing_check_in_progress"),
    ):
        if isinstance(p.get(attr), bool):
            values[key] = p[attr]
    for key, attr in (
        ("temperature_state", "ml_oor_temperature_state"),
        ("alert_state", "alert_notifier_fp_state_str"),
    ):
        raw = p.get(attr)
        if isinstance(raw, (str, int)) and raw not in ("", "<unset>"):
            values[key] = str(raw)[:64]
    return values


async def poll(host: str, device_id: str, model: str) -> dict[str, Any]:
    """Recheck identity before reading, even after a DHCP address change."""
    async with asyncio.timeout(6):
        if await identify(host) != (normalize_mac(device_id), model):
            raise ValueError("Phyn device mismatch")
        return telemetry(await _read(host, "attribute/get"))
