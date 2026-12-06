"""Shutdown drains everything: stalled handlers, delayed applies, drift; a failed start cleans up."""

from __future__ import annotations

import asyncio
import socket
import threading

import pytest

from bdh_fake_esphome import FakeDevice, FakeServer, ThreadedFakeServer, load_profile

from .conftest import Client, until


def _device(**kw):
    return FakeDevice(load_profile("econet_hpwh"), **kw)


async def test_stop_mid_stall():
    device = _device(latency=0.0)
    server = await FakeServer(device).start()
    client = await Client(server.port).connect()
    device.stall(3600)
    client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
    await until(lambda: device.commands)
    assert server._tasks  # a reader and a processor, the processor parked on the stall
    await asyncio.wait_for(server.stop(), 5)
    assert server._tasks == set() and server.connections == 0
    assert device.commands[0]["outcome"] == "cancelled"
    assert device.state["water_heater"]["custom_preset"] == "Off"
    await asyncio.wait_for(client.stopped.wait(), 3)
    await client.close()


async def test_stop_mid_apply():
    device = _device(latency=3600)
    server = await FakeServer(device).start()
    client = await Client(server.port).connect()
    client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
    await until(lambda: device.pending_applies())
    await asyncio.wait_for(server.stop(), 5)
    assert device.pending_applies() == {}
    assert device.commands[0]["outcome"] == "cancelled"
    assert device.state["water_heater"]["custom_preset"] == "Off"
    assert device.release_pending() == 0  # nothing left to run
    await client.close()


async def test_stop_cancels_drift():
    device = _device(latency=0.0)
    server = await FakeServer(device).start()
    device.start_drift(0.01)
    task = device._drift_task
    await asyncio.sleep(0.05)
    await asyncio.wait_for(server.stop(), 5)
    assert task.done() and device._drift_task is None
    temps = device.snapshot()["upper_tank_temperature"]
    await asyncio.sleep(0.05)
    assert device.snapshot()["upper_tank_temperature"] == temps


async def test_stop_is_idempotent(board):
    _, server = board
    await server.stop()
    await server.stop()


def test_threaded_stop_mid_stall():
    device = _device(latency=0.0)
    srv = ThreadedFakeServer(device).start()

    async def drive():
        client = await Client(srv.port).connect()
        srv.call(device.stall, 3600)
        client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
        await until(lambda: srv.commands())
        return client

    loop = asyncio.new_event_loop()
    try:
        client = loop.run_until_complete(drive())
        srv.stop()  # must not wait out the stall (call() times out after 10 s)
        assert not srv.running and srv.loop.is_closed()
        loop.run_until_complete(client.close())
    finally:
        loop.close()
    assert device.commands[0]["outcome"] == "cancelled"
    srv.stop()  # a second stop is a no-op


def test_failed_start_leaves_no_thread():
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    try:
        before = {t.ident for t in threading.enumerate()}
        srv = ThreadedFakeServer(_device(), port=busy.getsockname()[1])
        with pytest.raises(OSError):
            srv.start()
        assert not srv.running and srv.loop.is_closed()
        assert {t.ident for t in threading.enumerate() if t.is_alive()} <= before
        srv.stop()  # safe after a failed start
    finally:
        busy.close()
