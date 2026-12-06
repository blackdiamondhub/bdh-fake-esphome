"""Shared fixtures: a fake econet board on loopback and a connected real aioesphomeapi client."""

from __future__ import annotations

import asyncio
import time

import pytest
from aioesphomeapi import APIClient

from bdh_fake_esphome import FakeDevice, FakeServer, load_profile


async def until(predicate, timeout=3.0, interval=0.01):
    """Wait until ``predicate()`` is truthy; fail the test on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s")


class Client:
    """A real APIClient plus the latest state per object_id."""

    def __init__(self, port, password=""):
        self.api = APIClient("127.0.0.1", port, password, client_info="bdh-fake-esphome-tests")
        self.entities = {}
        self.services = []
        self.states = {}
        self.updates = []
        self.stopped = asyncio.Event()

    async def connect(self, subscribe=True):
        async def on_stop(expected_disconnect):
            self.stopped.set()

        await asyncio.wait_for(self.api.connect(on_stop=on_stop, login=True), 5)
        ents, self.services = await self.api.list_entities_services()
        self.entities = {e.object_id: e for e in ents}
        by_key = {e.key: e.object_id for e in ents}
        if subscribe:
            def on_state(s):
                oid = by_key.get(s.key, s.key)
                self.states[oid] = s
                self.updates.append((time.monotonic(), oid, s))

            self.api.subscribe_states(on_state)
            await until(lambda: len(self.states) >= len([e for e in ents if
                                                          type(e).__name__ != "ButtonInfo"]))
        return self

    def key(self, object_id):
        return self.entities[object_id].key

    async def close(self):
        try:
            await self.api.disconnect()
        except Exception:  # noqa: BLE001 - the link may already be gone
            pass


@pytest.fixture
def profile():
    return load_profile("econet_hpwh")


@pytest.fixture
async def board(profile):
    device = FakeDevice(profile, latency=0.05)
    async with FakeServer(device) as server:
        yield device, server


@pytest.fixture
async def client(board):
    _, server = board
    c = await Client(server.port).connect()
    yield c
    await c.close()
