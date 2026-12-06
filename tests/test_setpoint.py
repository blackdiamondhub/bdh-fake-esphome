"""Setpoints: stored in whole °F, reported in °C, clamped to the board's range."""

from __future__ import annotations

import pytest

from bdh_fake_esphome import FakeDevice, FakeServer, load_profile
from bdh_fake_esphome.behaviours import c_to_f, f_to_c

from .conftest import Client, until


async def _set_and_read(client, c):
    client.api.climate_command(client.key("water_heater"), target_temperature=c)
    before = len(client.updates)
    await until(lambda: any(oid == "water_heater" for _, oid, _ in client.updates[before:]))
    return client.states["water_heater"].target_temperature


@pytest.mark.parametrize("rounding,target,stored_f", [
    ("round", 49.0, 120),   # 120.2 °F
    ("round", 49.2, 121),   # 120.56 °F
    ("trunc", 49.2, 120),
    ("round", 70.0, 140),   # clamped to the visual max (60 °C)
    ("round", 30.0, 110),   # clamped to the visual min (43.33 °C)
])
async def test_setpoint_stored_in_whole_f(rounding, target, stored_f):
    device = FakeDevice(load_profile("econet_hpwh"), latency=0.0, rounding=rounding)
    async with FakeServer(device) as server:
        client = await Client(server.port).connect()
        try:
            got = await _set_and_read(client, target)
        finally:
            await client.close()
    assert got == pytest.approx(f_to_c(stored_f), abs=1e-4)
    assert device.memory["target_f"] == stored_f


@pytest.mark.parametrize("rounding", ["round", "trunc"])
def test_grid_readback_within_half_step(rounding):
    """Plan §5.6/§7.3: every 1 °C grid value reads back within step/2 (0.5 °C) either way."""
    device = FakeDevice(load_profile("econet_hpwh"), latency=0.0, rounding=rounding)
    beh = device.behaviour
    worst = 0.0
    for c in range(44, 61):
        f = beh._to_f(device, float(c))
        worst = max(worst, abs(f_to_c(f) - c))
    assert worst <= 0.5
    assert worst < 0.56  # 1 °F; the board can't do better than that
    assert round(c_to_f(43.33333)) == 110 and round(c_to_f(60.0)) == 140


async def test_panel_change_is_pushed_and_not_logged_as_command(board, client):
    device, _ = board
    device.panel_set("water_heater", target_f=125, preset="High Demand")
    await until(lambda: client.states["water_heater"].custom_preset == "High Demand")
    assert client.states["water_heater"].target_temperature == pytest.approx(f_to_c(125), abs=1e-4)
    assert client.states["mode"].state == "High Demand"
    assert device.commands == []
    assert device.panel_log[-1]["object_id"] == "water_heater"
