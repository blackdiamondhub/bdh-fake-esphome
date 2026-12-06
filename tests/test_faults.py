"""Faults: latency, dropped commands, link drops, stalls, an offline MCU, wrong password, noise."""

from __future__ import annotations

import asyncio

import pytest
from aioesphomeapi import APIClient, APIConnectionError

from bdh_fake_esphome import FakeDevice, FakeServer, load_profile

from .conftest import Client, until


async def test_latency_delays_apply_and_push(board, client):
    """Barrier, not a stopwatch: with an hour's latency nothing can apply until released."""
    device, _ = board
    device.latency = 3600
    client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
    await until(lambda: device.pending_applies())
    (seq, remaining), = device.pending_applies().items()
    assert 3500 < remaining <= 3600
    assert device.commands[0]["seq"] == seq and device.commands[0]["outcome"] == "pending"
    assert device.state["water_heater"]["custom_preset"] == "Off"
    assert client.states["water_heater"].custom_preset == "Off"
    assert device.release_pending() == 1
    await until(lambda: client.states["water_heater"].custom_preset == "Heat Pump")
    assert device.commands[0]["outcome"] == "applied"
    assert device.commands[0]["applied_at"] >= device.commands[0]["at"]
    assert device.pending_applies() == {}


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


async def test_stall_logs_on_receipt_and_defers_processing(board, client):
    """Commands show in the write log the moment they arrive; nothing is processed until the
    stall ends (an hour here, so only ``unstall()`` can end it)."""
    device, _ = board
    before = device.snapshot()
    device.stall(3600)
    key = client.key("water_heater")
    client.api.climate_command(key, custom_preset="Heat Pump")
    client.api.climate_command(key, custom_preset="Electric")
    await until(lambda: len(device.commands) == 2)
    assert [c["outcome"] for c in device.commands] == ["pending", "pending"]
    assert [c["fields"] for c in device.commands] == [{"custom_preset": "Heat Pump"},
                                                      {"custom_preset": "Electric"}]
    assert device.pending_applies() == {}
    assert device.snapshot() == before
    assert client.states["water_heater"].custom_preset == "Off"
    device.unstall()
    await until(lambda: client.states["water_heater"].custom_preset == "Electric")
    assert [c["outcome"] for c in device.commands] == ["applied", "applied"]


async def test_stall_shows_in_control_log(board, client):
    """The same through the control channel's ``/commands``."""
    import json
    import urllib.request

    from bdh_fake_esphome import ControlServer

    device, api = board
    control = await ControlServer(device, "t0ken", api_server=api).start()
    try:
        await asyncio.to_thread(_post, control.port, "/stall", {"seconds": 3600})
        assert device.stalled
        client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")

        def get(path):
            req = urllib.request.Request(f"http://127.0.0.1:{control.port}{path}",
                                         headers={"Authorization": "Bearer t0ken"})
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read())

        log = []
        for _ in range(300):
            log = await asyncio.to_thread(get, "/commands")
            if log:
                break
            await asyncio.sleep(0.01)
        assert len(log) == 1 and log[0]["outcome"] == "pending"
        state = await asyncio.to_thread(get, "/state")
        assert state["water_heater"]["custom_preset"] == "Off"
    finally:
        device.unstall()
        await control.stop()


def _post(port, path, body):
    import json
    import urllib.request

    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                 method="POST", headers={"Authorization": "Bearer t0ken"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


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
