"""The control side channel and the CLI's safety checks."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import urllib.request

import pytest

from bdh_fake_esphome import ControlServer, FakeDevice, FakeServer, ThreadedFakeServer, load_profile

from .conftest import Client, until

TOKEN = "test-token-not-secret"


def http(port, method, path, body=None, token=TOKEN):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


@pytest.fixture
async def stack():
    device = FakeDevice(load_profile("econet_hpwh"), latency=0.05)
    async with FakeServer(device) as api:
        control = await ControlServer(device, TOKEN, api_server=api).start()
        try:
            yield device, api, control
        finally:
            await control.stop()


async def call(*args, **kwargs):
    return await asyncio.to_thread(http, *args, **kwargs)


async def test_token_required(stack):
    _, _, control = stack
    assert (await call(control.port, "GET", "/commands", token=None))[0] == 401
    assert (await call(control.port, "GET", "/commands", token="wrong"))[0] == 401
    status, body = await call(control.port, "GET", "/health")
    assert status == 200 and body["ok"] is True


async def test_routes_and_methods(stack):
    _, _, control = stack
    assert (await call(control.port, "GET", "/nope"))[0] == 404
    assert (await call(control.port, "GET", "/stall"))[0] == 405
    assert (await call(control.port, "POST", "/state", {}))[0] == 405
    assert (await call(control.port, "POST", "/latency", {}))[0] == 400


async def test_commands_log_and_panel_set(stack):
    device, api, control = stack
    client = await Client(api.port).connect()
    try:
        client.api.climate_command(client.key("water_heater"), custom_preset="Heat Pump")
        await until(lambda: client.states["water_heater"].custom_preset == "Heat Pump")
        status, log = await call(control.port, "GET", "/commands")
        assert status == 200 and len(log) == 1 and log[0]["outcome"] == "applied"
        assert (await call(control.port, "POST", "/panel_set",
                           {"object_id": "water_heater", "preset": "Electric"}))[0] == 200
        await until(lambda: client.states["water_heater"].custom_preset == "Electric")
        assert len((await call(control.port, "GET", "/commands"))[1]) == 1
        assert (await call(control.port, "POST", "/commands/clear", {}))[0] == 200
        assert (await call(control.port, "GET", "/commands"))[1] == []
        status, state = await call(control.port, "GET", "/state")
        assert state["water_heater"]["custom_preset"] == "Electric"
        assert (await call(control.port, "POST", "/drop_next", {"n": 2}))[0] == 200
        assert device.drop_next == 2
        assert (await call(control.port, "POST", "/mcu_offline", {"offline": True}))[0] == 200
        assert device.mcu_online is False
    finally:
        await client.close()


def test_threaded_server_for_sync_tests():
    device = FakeDevice(load_profile("econet_hpwh"), latency=0.0)
    with ThreadedFakeServer(device) as srv:
        async def drive():
            client = await Client(srv.port).connect()
            try:
                client.api.climate_command(client.key("water_heater"), custom_preset="Eco Mode")
                await until(lambda: client.states["water_heater"].custom_preset == "Eco Mode")
            finally:
                await client.close()

        asyncio.run(drive())
        assert [c["outcome"] for c in srv.commands()] == ["applied"]
        srv.call(device.panel_set, "vacation", state="Permanent")
        assert srv.call(lambda: device.state["vacation"]["state"]) == "Permanent"


def _cli(*args, token=TOKEN):
    env = dict(os.environ)
    env.pop("FAKE_ESPHOME_TOKEN", None)
    if token:
        env["FAKE_ESPHOME_TOKEN"] = token
    return subprocess.run([sys.executable, "-m", "bdh_fake_esphome", *args], env=env,
                          capture_output=True, text=True, timeout=20)


def test_cli_needs_a_token():
    r = _cli("--port", "0", "--control-port", "0", token=None)
    assert r.returncode != 0 and "FAKE_ESPHOME_TOKEN" in r.stderr


def test_cli_keeps_control_on_loopback():
    r = _cli("--port", "0", "--control-port", "0", "--control-host", "0.0.0.0")
    assert r.returncode != 0 and "loopback" in r.stderr


def test_cli_never_prints_the_token():
    import queue
    import threading

    proc = subprocess.Popen([sys.executable, "-m", "bdh_fake_esphome", "--port", "0",
                             "--control-port", "0"],
                            env={**os.environ, "FAKE_ESPHOME_TOKEN": TOKEN},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines: queue.Queue = queue.Queue()
    reader = threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout], daemon=True)
    reader.start()
    try:
        line = lines.get(timeout=15)  # bounded: a hung start fails instead of blocking
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        reader.join(5)
    out = line + "".join(lines.queue)
    assert "native API" in out
    assert TOKEN not in out
