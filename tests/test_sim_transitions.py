"""Simulator-only raw mode transitions (``sim_mode_transitions``), off by default.

Never seen on a real board; kept for tests that want a raw mode command to do something.
"""

from __future__ import annotations

from aioesphomeapi import ClimateMode

from bdh_fake_esphome import FakeDevice, FakeServer, load_profile

from .conftest import Client, until


def test_off_by_default():
    assert FakeDevice(load_profile("econet_hpwh")).sim_mode_transitions is False


async def test_mode_off_and_auto_when_enabled():
    device = FakeDevice(load_profile("econet_hpwh"), latency=0.0, sim_mode_transitions=True)
    async with FakeServer(device) as server:
        client = await Client(server.port).connect()
        try:
            key = client.key("water_heater")
            client.api.climate_command(key, custom_preset="Eco Mode")
            await until(lambda: client.states["water_heater"].custom_preset == "Eco Mode")
            client.api.climate_command(key, mode=ClimateMode.OFF)
            await until(lambda: client.states["water_heater"].custom_preset == "Off")
            assert client.states["water_heater"].mode == ClimateMode.AUTO
            client.api.climate_command(key, mode=ClimateMode.AUTO)
            await until(lambda: client.states["water_heater"].custom_preset == "Eco Mode")
        finally:
            await client.close()
    assert [c["outcome"] for c in device.commands] == ["applied"] * 3
