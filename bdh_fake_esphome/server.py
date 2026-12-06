"""The native-API server, and a threaded wrapper for synchronous tests."""

from __future__ import annotations

import asyncio
import concurrent.futures
import hmac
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
        self.authenticated = False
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
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        transport = self.writer.transport
        if transport and not transport.is_closing():
            transport.abort()


# Requests a client may send before it has authenticated (ESPHome's connection-setup set).
PRE_AUTH = {"HelloRequest", "AuthenticationRequest", "DisconnectRequest", "PingRequest",
            "DeviceInfoRequest"} | IGNORED


def is_command(name: str) -> bool:
    return name.endswith("CommandRequest") or name == "ExecuteServiceRequest"


class FakeServer:
    """Serve one ``FakeDevice`` over the native API (plaintext).

    Binds to loopback by default. ``password`` mimics the legacy API password, per connection: until
    a client sends the right one, only connection-setup requests (hello, auth, ping, device info,
    disconnect) are answered. Anything else (list entities, subscribe, a command) closes the link,
    and a command is logged with outcome ``unauthenticated`` and never applied. A wrong password
    gets ``invalid_password`` and the link closes. With no password, every connection is open.

    Each connection has a reader and a processor: the reader logs commands the moment they arrive
    (so the write log shows them during a stall); the processor handles messages in order once the
    stall ends. ``stop()`` cancels both, every delayed apply and the drift task.
    """

    def __init__(self, device: FakeDevice, host: str = "127.0.0.1", port: int = 0,
                 password: str | None = None):
        self.device = device
        self.host = host
        self.port = port
        self.password = password
        self._server: asyncio.base_events.Server | None = None
        self._conns: set[_Conn] = set()
        self._tasks: set[asyncio.Task] = set()

    async def start(self):
        self.device.bind_loop(asyncio.get_running_loop())
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        server, self._server = self._server, None
        if server:
            server.close()
        for conn in list(self._conns):
            conn.abort()
        tasks = [t for t in self._tasks if t is not asyncio.current_task()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.device.close()
        if server:
            await server.wait_closed()

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    @property
    def connections(self) -> int:
        return len(self._conns)

    def _track(self, task: asyncio.Task):
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._track(asyncio.current_task())
        dev = self.device
        session = dev.new_session(writer.get_extra_info("peername"))
        conn = _Conn(dev, writer, session)
        conn.authenticated = self.password is None
        self._conns.add(conn)
        dev.add_disconnector(conn.abort)
        queue: asyncio.Queue = asyncio.Queue()
        proc = asyncio.create_task(self._process(conn, queue))
        self._track(proc)
        try:
            while not proc.done():
                _, msg = await read_message(reader)
                if msg is None:
                    continue
                entry = dev.log_command(session, msg) if is_command(type(msg).__name__) else None
                queue.put_nowait((msg, entry))
        except (asyncio.IncompleteReadError, ConnectionError, FrameError, OSError):
            pass
        finally:
            queue.put_nowait(None)
            try:
                # Messages already received are still handled (after any stall), as on a board.
                await proc
            finally:
                if not proc.done():
                    proc.cancel()
                    await asyncio.gather(proc, return_exceptions=True)
                elif not proc.cancelled():
                    # The link closed with commands still queued: they were never processed.
                    while not queue.empty():
                        item = queue.get_nowait()
                        if item and item[1] is not None and item[1]["outcome"] == "pending":
                            dev.refuse_command(item[1], "dropped",
                                               "link closed before processing")
                dev.remove_listener(conn.send)
                dev.remove_disconnector(conn.abort)
                dev.close_session(session)
                self._conns.discard(conn)
                if not writer.is_closing():
                    writer.close()

    async def _process(self, conn: _Conn, queue: asyncio.Queue):
        dev, writer, session = self.device, conn.writer, conn.session
        info = dev.profile["device_info"]
        try:
            while True:
                item = await queue.get()
                if item is None:
                    return
                await dev.wait_unstalled()
                msg, entry = item
                name = type(msg).__name__
                if not conn.authenticated and name not in PRE_AUTH:
                    if entry is not None:
                        dev.refuse_command(entry, "unauthenticated",
                                           "sent before a valid password; link closed")
                    log.debug("unauthenticated %s; closing", name)
                    conn.abort()
                    return
                if name == "HelloRequest":
                    dev.sessions[session - 1]["client_info"] = msg.client_info
                    conn.send(api_pb2.HelloResponse(
                        api_version_major=API_VERSION[0], api_version_minor=API_VERSION[1],
                        server_info=f"{info.get('name', 'fake')} (esphome v{info.get('esphome_version', '')})",
                        name=info.get("name", "")))
                elif name == "AuthenticationRequest":
                    if self.password is not None:
                        if not hmac.compare_digest(msg.password.encode(), self.password.encode()):
                            conn.send(api_pb2.AuthenticationResponse(invalid_password=True))
                            await writer.drain()
                            conn.abort()
                            return
                        conn.authenticated = True
                        conn.send(api_pb2.AuthenticationResponse(invalid_password=False))
                elif name == "DisconnectRequest":
                    conn.send(api_pb2.DisconnectResponse())
                    await writer.drain()
                    conn.abort()
                    return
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
                elif entry is not None:
                    if dev.process_command(entry, msg):
                        conn.abort()
                        return
                elif name not in IGNORED:
                    log.debug("ignoring %s", name)
                await writer.drain()
        except (ConnectionError, OSError):
            conn.abort()


class ThreadedFakeServer:
    """Run a ``FakeServer`` (and optionally its control channel) on a private loop in a thread.

    For synchronous tests (Django): ``with ThreadedFakeServer(device) as srv: srv.port ...``.
    ``srv.call(fn, *args)`` runs a device operation on the server's loop and returns its result.
    A failed ``start()`` (port in use) stops the thread before it raises.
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

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def start(self):
        self._thread.start()
        try:
            asyncio.run_coroutine_threadsafe(self.server.start(), self.loop).result(10)
        except BaseException:
            self._halt()
            raise
        return self

    def stop(self):
        if self.loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self.server.stop(), self.loop).result(10)
        finally:
            self._halt()

    def _halt(self):
        if self._thread.is_alive():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(10)
        if not self.loop.is_closed():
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
