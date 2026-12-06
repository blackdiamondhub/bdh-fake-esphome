"""The native-API server, and a threaded wrapper for synchronous tests."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading

from aioesphomeapi import api_pb2

from .device import FakeDevice
from .frame import FrameError, encode, read_message

log = logging.getLogger("bdh_fake_esphome")

API_VERSION = (1, 10)
IGNORED = {"PingResponse", "GetTimeResponse", "SubscribeLogsRequest",
           "SubscribeHomeassistantServicesRequest", "SubscribeHomeAssistantStatesRequest",
           "SubscribeHomeAssistantServicesRequest"}


class _Conn:
    def __init__(self, device: FakeDevice, writer: asyncio.StreamWriter, session: int):
        self.device = device
        self.writer = writer
        self.session = session
        self.pending: list = []
        self._flush_handle = None

    def send(self, msg):
        if self.writer.is_closing():
            return
        if self.device.stalled:
            self.pending.append(msg)
            if self._flush_handle is None:
                self._flush_handle = asyncio.get_running_loop().call_later(0.05, self._flush)
            return
        self.writer.write(encode(msg))

    def _flush(self):
        self._flush_handle = None
        if self.device.stalled:
            self._flush_handle = asyncio.get_running_loop().call_later(0.05, self._flush)
            return
        pending, self.pending = self.pending, []
        for msg in pending:
            if not self.writer.is_closing():
                self.writer.write(encode(msg))

    def abort(self):
        transport = self.writer.transport
        if transport and not transport.is_closing():
            transport.abort()


class FakeServer:
    """Serve one ``FakeDevice`` over the native API (plaintext).

    Binds to loopback by default. ``password`` mimics the legacy API password: a wrong one gets
    ``invalid_password``; with no password set, authentication is never answered, as on current
    firmware.
    """

    def __init__(self, device: FakeDevice, host: str = "127.0.0.1", port: int = 0,
                 password: str | None = None):
        self.device = device
        self.host = host
        self.port = port
        self.password = password
        self._server: asyncio.base_events.Server | None = None
        self._conns: set[_Conn] = set()

    async def start(self):
        self.device.bind_loop(asyncio.get_running_loop())
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        for conn in list(self._conns):
            conn.abort()
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    @property
    def connections(self) -> int:
        return len(self._conns)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        dev = self.device
        session = dev.new_session(writer.get_extra_info("peername"))
        conn = _Conn(dev, writer, session)
        self._conns.add(conn)
        dev.add_disconnector(conn.abort)
        info = dev.profile["device_info"]
        try:
            while True:
                _, msg = await read_message(reader)
                await dev.wait_unstalled()
                if msg is None:
                    continue
                name = type(msg).__name__
                if name == "HelloRequest":
                    dev.sessions[session - 1]["client_info"] = msg.client_info
                    conn.send(api_pb2.HelloResponse(
                        api_version_major=API_VERSION[0], api_version_minor=API_VERSION[1],
                        server_info=f"{info.get('name', 'fake')} (esphome v{info.get('esphome_version', '')})",
                        name=info.get("name", "")))
                elif name == "AuthenticationRequest":
                    if self.password is not None and msg.password != self.password:
                        conn.send(api_pb2.AuthenticationResponse(invalid_password=True))
                        await writer.drain()
                        break
                elif name == "DisconnectRequest":
                    conn.send(api_pb2.DisconnectResponse())
                    await writer.drain()
                    break
                elif name == "PingRequest":
                    conn.send(api_pb2.PingResponse())
                elif name == "DeviceInfoRequest":
                    conn.send(dev.device_info_proto())
                elif name == "ListEntitiesRequest":
                    for m in dev.entity_protos():
                        conn.send(m)
                    conn.send(api_pb2.ListEntitiesDoneResponse())
                elif name == "SubscribeStatesRequest":
                    dev.add_listener(conn.send)
                    for m in dev.state_protos():
                        conn.send(m)
                elif name.endswith("CommandRequest") or name == "ExecuteServiceRequest":
                    if dev.receive_command(session, msg):
                        conn.abort()
                        break
                elif name not in IGNORED:
                    log.debug("ignoring %s", name)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, FrameError, OSError):
            pass
        finally:
            dev.remove_listener(conn.send)
            dev.remove_disconnector(conn.abort)
            dev.close_session(session)
            self._conns.discard(conn)
            if not writer.is_closing():
                writer.close()


class ThreadedFakeServer:
    """Run a ``FakeServer`` (and optionally its control channel) on a private loop in a thread.

    For synchronous tests (Django): ``with ThreadedFakeServer(device) as srv: srv.port ...``.
    ``srv.call(fn, *args)`` runs a device operation on the server's loop and returns its result.
    """

    def __init__(self, device: FakeDevice, host: str = "127.0.0.1", port: int = 0,
                 password: str | None = None):
        self.device = device
        self.server = FakeServer(device, host, port, password)
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name="fake-esphome",
                                        daemon=True)

    @property
    def port(self) -> int:
        return self.server.port

    @property
    def host(self) -> str:
        return self.server.host

    def start(self):
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self.server.start(), self.loop).result(10)
        return self

    def stop(self):
        try:
            asyncio.run_coroutine_threadsafe(self.server.stop(), self.loop).result(10)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(10)
            self.loop.close()

    def call(self, fn, *args, **kwargs):
        fut: concurrent.futures.Future = concurrent.futures.Future()

        def run():
            try:
                fut.set_result(fn(*args, **kwargs))
            except BaseException as err:  # noqa: BLE001 - handed back to the caller
                fut.set_exception(err)

        self.loop.call_soon_threadsafe(run)
        return fut.result(10)

    def commands(self) -> list[dict]:
        return self.call(lambda: [dict(c) for c in self.device.commands])

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
