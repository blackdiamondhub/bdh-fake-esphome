"""Unauthenticated access to both channels: the native API's password and the control token."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

import pytest
from aioesphomeapi import api_pb2

from bdh_fake_esphome import ControlServer, FakeDevice, FakeServer, load_profile
from bdh_fake_esphome.frame import encode, read_message

from .conftest import Client, until

PASSWORD = "pw-not-secret"
TOKEN = "test-token-not-secret"
CLIMATE_KEY = 428570838


async def _raw_session(port, *messages):
    """Send ``messages`` on a raw link; return every message type the board sent before EOF."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    for m in messages:
        writer.write(encode(m))
    await writer.drain()
    got = []
    try:
        while True:
            _, msg = await asyncio.wait_for(read_message(reader), 3)
            got.append(type(msg).__name__)
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        writer.close()
    return got


@pytest.fixture
async def locked():
    device = FakeDevice(load_profile("econet_hpwh"), latency=0.0)
    async with FakeServer(device, password=PASSWORD) as server:
        yield device, server


async def test_list_entities_without_auth_closes_the_link(locked):
    _, server = locked
    got = await _raw_session(server.port, api_pb2.HelloRequest(client_info="raw"),
                             api_pb2.DeviceInfoRequest(), api_pb2.ListEntitiesRequest())
    assert got == ["HelloResponse", "DeviceInfoResponse"]


async def test_command_without_auth_is_refused_and_never_applied(locked):
    device, server = locked
    before = device.snapshot()
    cmd = api_pb2.ClimateCommandRequest(key=CLIMATE_KEY, has_custom_preset=True,
                                        custom_preset="Heat Pump")
    got = await _raw_session(server.port, api_pb2.HelloRequest(client_info="raw"), cmd)
    assert got == ["HelloResponse"]
    assert [(c["outcome"], c["fields"]) for c in device.commands] == [
        ("unauthenticated", {"custom_preset": "Heat Pump"})]
    assert device.snapshot() == before


async def test_subscribe_without_auth_gets_no_state(locked):
    _, server = locked
    got = await _raw_session(server.port, api_pb2.HelloRequest(client_info="raw"),
                             api_pb2.SubscribeStatesRequest())
    assert got == ["HelloResponse"]


async def test_wrong_password_then_command_is_never_processed(locked):
    device, server = locked
    cmd = api_pb2.ClimateCommandRequest(key=CLIMATE_KEY, has_custom_preset=True,
                                        custom_preset="Heat Pump")
    got = await _raw_session(server.port, api_pb2.HelloRequest(client_info="raw"),
                             api_pb2.AuthenticationRequest(password="nope"), cmd)
    assert got == ["HelloResponse", "AuthenticationResponse"]
    # The command arrived (logged on receipt) but the link closed before it was processed.
    await asyncio.sleep(0)
    assert device.state["water_heater"]["custom_preset"] == "Off"
    assert all(c["outcome"] != "applied" for c in device.commands)


async def test_auth_is_per_connection(locked):
    """One authenticated link doesn't open another."""
    device, server = locked
    good = await Client(server.port, password=PASSWORD).connect()
    try:
        good.api.climate_command(good.key("water_heater"), custom_preset="Electric")
        await until(lambda: good.states["water_heater"].custom_preset == "Electric")
        got = await _raw_session(server.port, api_pb2.HelloRequest(client_info="raw"),
                                 api_pb2.ListEntitiesRequest())
        assert got == ["HelloResponse"]
    finally:
        await good.close()
    assert [c["outcome"] for c in device.commands] == ["applied"]


async def test_no_password_means_open(board):
    _, server = board
    got = await _raw_session(server.port, api_pb2.HelloRequest(client_info="raw"),
                             api_pb2.ListEntitiesRequest(), api_pb2.DisconnectRequest())
    assert got[0] == "HelloResponse" and "ListEntitiesDoneResponse" in got
    assert got[-1] == "DisconnectResponse"


# -- control channel ---------------------------------------------------------------------------

def _http(port, method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as err:
        return err.code


@pytest.mark.parametrize("token", [None, "wrong", f"{TOKEN}x"])
@pytest.mark.parametrize("method,path,body", [
    ("POST", "/panel_set", {"object_id": "water_heater", "preset": "Electric"}),
    ("POST", "/stall", {"seconds": 3600}),
    ("POST", "/mcu_offline", {"offline": True}),
    ("POST", "/commands/clear", {}),
    ("GET", "/commands", None),
    ("GET", "/state", None),
])
async def test_control_refuses_without_the_token(board, token, method, path, body):
    device, api = board
    device.commands.append({"seq": 0, "outcome": "applied"})
    before = device.snapshot()
    control = await ControlServer(device, TOKEN, api_server=api).start()
    try:
        status = await asyncio.to_thread(_http, control.port, method, path, body, token)
    finally:
        await control.stop()
    assert status == 401
    assert device.snapshot() == before
    assert not device.stalled and device.mcu_online
    assert len(device.commands) == 1 and device.panel_log == []


@pytest.mark.parametrize("host", ["0.0.0.0", "", "::", "203.0.113.7", "example.org"])
def test_control_server_refuses_non_loopback_binds(host):
    device = FakeDevice(load_profile("econet_hpwh"))
    with pytest.raises(ValueError, match="loopback"):
        ControlServer(device, TOKEN, host=host)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_control_server_allows_loopback(host):
    ControlServer(FakeDevice(load_profile("econet_hpwh")), TOKEN, host=host)


async def test_control_server_remote_bind_needs_opt_in():
    device = FakeDevice(load_profile("econet_hpwh"))
    control = await ControlServer(device, TOKEN, host="0.0.0.0", allow_remote=True).start()
    await control.stop()
