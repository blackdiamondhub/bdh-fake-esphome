"""Faults: latency, dropped commands, link drops, stalls, an offline MCU, wrong password, noise."""

from __future__ import annotations

import asyncio
import time

import pytest
from aioesphomeapi import APIClient, APIConnectionError

from bdh_fake_esphome import FakeDevice, FakeServer, load_profile

from .conftest import Client, until


async def test_latency_delays_apply_and_push(board, client):
    device, _ = board
    device.latency = 0.4
    t0 = time.monotonic()
    client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
    await until(lambda: device.commands)
    assert device.commands[0]["outcome"] == "pending"
    await until(lambda: client.states["water_heater"].custom_preset == "Heat Pump")
    assert time.monotonic() - t0 >= 0.35
    assert device.commands[0]["outcome"] == "applied"
    assert device.commands[0]["applied_at"] >= device.commands[0]["at"]


async def test_drop_next(board, client):
    device, _ = board
    device.drop_next = 1
    key = client.key("water_heater")
    client.api.climate_command(key, custom_preset="Heat Pump")
    client.api.climate_command(key, custom_preset="Electric")
    await until(lambda: client.states["water_heater"].custom_preset == "Electric")
    assert [c["outcome"] for c in device.commands] == ["dropped", "applied"]


@pytest.mark.parametrize("apply", [True, False])
async def test_disconnect_after_receive(board, client, apply):
    device, server = board
    device.disconnect_after_receive = {"apply": apply}
    client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
    await asyncio.wait_for(client.stopped.wait(), 3)
    await asyncio.sleep(0.15)  # past the latency
    second = await Client(server.port).connect()
    try:
        preset = second.states["water_heater"].custom_preset
    finally:
        await second.close()
    assert preset == ("Heat Pump" if apply else "Off")
    assert device.commands[0]["outcome"] == ("applied" if apply else "dropped")
    assert device.commands[0]["note"] == "link dropped after receive"


async def test_disconnect_all(board, client):
    device, _ = board
    device.disconnect_all()
    await asyncio.wait_for(client.stopped.wait(), 3)


async def test_mcu_offline(board, client):
    device, _ = board
    device.set_mcu_online(False)
    await until(lambda: client.states["microcontroller_connected"].state is False)
    client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
    await until(lambda: device.commands)
    await asyncio.sleep(0.15)
    assert device.commands[0]["outcome"] == "offline"
    assert client.states["water_heater"].custom_preset == "Off"
    device.set_mcu_online(True)
    await until(lambda: client.states["microcontroller_connected"].state is True)


async def test_stall_holds_everything(board, client):
    device, _ = board
    device.stall(0.6)
    t0 = time.monotonic()
    client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
    await until(lambda: client.states["water_heater"].custom_preset == "Heat Pump", timeout=3)
    assert time.monotonic() - t0 >= 0.55


async def test_wrong_password():
    device = FakeDevice(load_profile("econet_hpwh"), latency=0.0)
    async with FakeServer(device, password="secret") as server:
        api = APIClient("127.0.0.1", server.port, "nope", client_info="t")
        await asyncio.wait_for(api.connect(login=True), 5)
        # The rejection arrives just after hello and the board closes the link.
        await asyncio.sleep(0.3)
        with pytest.raises(APIConnectionError):
            await api.device_info()
        assert device.sessions[0]["closed_at"] is not None
        good = await Client(server.port, password="secret").connect()
        await good.close()


async def test_noise_preamble_is_refused(board):
    _, server = board
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    writer.write(b"\x01\x00\x00")
    await writer.drain()
    assert await asyncio.wait_for(reader.read(), 3) == b""
    writer.close()
