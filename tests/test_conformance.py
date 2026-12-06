"""Conformance: a real aioesphomeapi client sees the fake as it sees the real board."""

from __future__ import annotations

import dataclasses
import enum

from aioesphomeapi import ClimateMode

from .conftest import until


def plain(obj):
    if dataclasses.is_dataclass(obj):
        return {f.name: plain(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, enum.Enum):
        return obj.name
    if isinstance(obj, (list, tuple)):
        return [plain(x) for x in obj]
    if isinstance(obj, float) and obj != obj:
        return None
    return obj


def covers(got, want):
    """``got`` has every field of ``want`` with an equal value; newer clients may add fields."""
    if isinstance(want, dict):
        return isinstance(got, dict) and all(covers(got.get(k), v) for k, v in want.items())
    if isinstance(want, list):
        return isinstance(got, list) and len(got) == len(want) and all(
            covers(g, w) for g, w in zip(got, want))
    return close(got, want)


def close(a, b, eps=1e-4):
    if isinstance(a, float) or isinstance(b, float):
        return abs(float(a) - float(b)) < eps
    return a == b


async def test_device_info_round_trips(client, profile):
    info = plain(await client.api.device_info())
    want = profile["device_info"]
    diffs = {k: (info.get(k), v) for k, v in want.items() if not close(info.get(k), v)}
    assert not diffs, diffs
    assert info["mac_address"] == "02:00:00:00:00:01"


async def test_entities_round_trip(client, profile):
    for e in profile["entities"]:
        got = plain(client.entities[e["object_id"]])
        diffs = {k: (got.get(k), v) for k, v in e.items() if k != "type" and not close(got.get(k), v)}
        assert not diffs, (e["object_id"], diffs)
        assert type(client.entities[e["object_id"]]).__name__ == e["type"]
    assert len(client.entities) == len(profile["entities"])
    got = sorted((plain(s) for s in client.services), key=lambda s: s["key"])
    assert covers(got, sorted(profile["services"], key=lambda s: s["key"]))


async def test_initial_states_match_profile(client, profile):
    by_key = {e["key"]: e["object_id"] for e in profile["entities"]}
    for s in profile["states"]:
        got = plain(client.states[by_key[s["key"]]])
        diffs = {k: (got.get(k), v) for k, v in s.items()
                 if k not in ("type", "object_id") and not close(got.get(k), v)}
        assert not diffs, (s["object_id"], diffs)
    wh = client.states["water_heater"]
    assert wh.custom_preset == "Off" and wh.mode == ClimateMode.AUTO
    assert abs(wh.target_temperature - 55.0) < 1e-4


async def test_preset_heat_pump_then_off(board, client):
    device, _ = board
    key = client.key("water_heater")
    client.api.climate_command(key, custom_preset="Heat Pump")
    await until(lambda: client.states["water_heater"].custom_preset == "Heat Pump")
    assert client.states["water_heater"].mode == ClimateMode.AUTO
    await until(lambda: client.states["mode"].state == "Heat Pump")

    # Lead Q4: the contract's `off` maps to preset Off, and the board reports AUTO + Off.
    client.api.climate_command(key, custom_preset="Off")
    await until(lambda: client.states["water_heater"].custom_preset == "Off")
    assert client.states["water_heater"].mode == ClimateMode.AUTO
    await until(lambda: client.states["mode"].state == "Off: Disabled")
    assert [c["fields"] for c in device.commands] == [{"custom_preset": "Heat Pump"},
                                                      {"custom_preset": "Off"}]
    assert all(c["outcome"] == "applied" for c in device.commands)


async def test_every_supported_preset(client, profile):
    key = client.key("water_heater")
    for preset in client.entities["water_heater"].supported_custom_presets:
        client.api.climate_command(key, custom_preset=preset)
        await until(lambda p=preset: client.states["water_heater"].custom_preset == p)


async def test_raw_mode_commands_are_logged_and_ignored(board, client):
    """The capture proves the states the board reports, not what a raw mode command does, so by
    default the fake ignores raw mode commands rather than invent a transition."""
    device, _ = board
    key = client.key("water_heater")
    client.api.climate_command(key, custom_preset="Eco Mode")
    await until(lambda: client.states["water_heater"].custom_preset == "Eco Mode")
    before = device.snapshot()
    client.api.climate_command(key, mode=ClimateMode.OFF)
    client.api.climate_command(key, mode=ClimateMode.AUTO)
    await until(lambda: len(device.commands) == 3 and device.commands[-1]["outcome"] != "pending")
    assert [c["outcome"] for c in device.commands[1:]] == ["ignored", "ignored"]
    assert "sim_mode_transitions" in device.commands[1]["note"]
    assert device.snapshot() == before


async def test_unknown_preset_is_ignored(board, client):
    device, _ = board
    client.api.climate_command(client.key("water_heater"), custom_preset="Turbo")
    await until(lambda: device.commands and device.commands[-1]["outcome"] == "ignored")
    assert client.states["water_heater"].custom_preset == "Off"


async def test_vacation_select(board, client):
    device, _ = board
    key = client.key("vacation")
    client.api.select_command(key, "Permanent")
    await until(lambda: client.states["vacation"].state == "Permanent")
    client.api.select_command(key, "Bogus")
    await until(lambda: device.commands[-1]["outcome"] == "ignored")
    assert client.states["vacation"].state == "Permanent"
    client.api.select_command(key, "Off")
    await until(lambda: client.states["vacation"].state == "Off")


async def test_switch_button_and_service_are_logged_never_applied(board, client):
    device, _ = board
    before = device.snapshot()
    client.api.switch_command(client.key("screen_unit_in__c"), False)
    client.api.button_command(client.key("restart_microcontroller"))
    service = next(s for s in client.services if s.name == "write_enum")
    await client.api.execute_service(service, {"datapoint_id": "WHTRENAB", "value": 0})
    await until(lambda: len(device.commands) == 3)
    assert [c["kind"] for c in device.commands] == ["switch", "button", "execute_service"]
    assert all(c["outcome"] == "ignored" for c in device.commands)
    assert device.commands[2]["object_id"] == "write_enum"
    assert device.snapshot() == before


async def test_client_reconnects_and_sees_applied_state(board, client):
    device, server = board
    client.api.climate_command(client.key("water_heater"), custom_preset="Electric")
    await until(lambda: client.states["water_heater"].custom_preset == "Electric")
    from .conftest import Client
    second = await Client(server.port).connect()
    try:
        assert second.states["water_heater"].custom_preset == "Electric"
        assert len(device.sessions) == 2
        assert device.sessions[1]["client_info"] == "bdh-fake-esphome-tests"
    finally:
        await second.close()
