"""The test-only control side channel: a tiny HTTP/1.1 JSON API with a bearer token.

Routes (all need ``Authorization: Bearer <token>``):
  GET  /health                     {"ok": true, "port": <native API port>, "connections": n}
  GET  /state                      current entity states by object_id
  GET  /commands                   every command message received (the write log)
  POST /commands/clear
  GET  /sessions                   native-API sessions (peer, client_info, opened/closed)
  POST /panel_set                  {"object_id", ...values}   an external change
  POST /latency                    {"seconds"}
  POST /drop_next                  {"n"}
  POST /disconnect                 drop every native-API link now
  POST /disconnect_after_receive   {"apply": true|false}
  POST /stall                      {"seconds"}
  POST /mcu_offline                {"offline": true|false}
  POST /drift                      {"interval"}
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json

from .device import FakeDevice

MAX_BODY = 64 * 1024


def is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


class ControlServer:
    """The control channel. Binds to loopback only unless ``allow_remote=True`` (a private
    container test network). An empty host (every interface) counts as remote."""

    def __init__(self, device: FakeDevice, token: str, host: str = "127.0.0.1", port: int = 0,
                 api_server=None, *, allow_remote: bool = False):
        if not token:
            raise ValueError("the control channel needs a token")
        if not is_loopback(host) and not allow_remote:
            raise ValueError(f"the control channel binds to loopback unless allow_remote is set "
                             f"(got {host!r})")
        self.device = device
        self.token = token
        self.host = host
        self.port = port
        self.api_server = api_server
        self._server = None

    async def start(self):
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader, writer):
        try:
            status, body = await self._serve(reader)
        except Exception as err:  # noqa: BLE001 - a test fixture answers, it doesn't crash
            status, body = 500, {"ok": False, "error": f"{type(err).__name__}: {err}"}
        data = json.dumps(body, default=str).encode()
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found",
                  405: "Method Not Allowed", 413: "Payload Too Large"}.get(status, "Error")
        writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
                     f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
        try:
            await writer.drain()
        finally:
            writer.close()

    async def _serve(self, reader):
        request_line = (await reader.readline()).decode("latin-1").strip()
        parts = request_line.split()
        if len(parts) != 3:
            return 400, {"ok": False, "error": "bad request line"}
        method, path, _ = parts
        headers = {}
        while True:
            line = (await reader.readline()).decode("latin-1")
            if line in ("\r\n", "\n", ""):
                break
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        auth = headers.get("authorization", "")
        if not hmac.compare_digest(auth.encode(), f"Bearer {self.token}".encode()):
            return 401, {"ok": False, "error": "token required"}
        length = int(headers.get("content-length") or 0)
        if length > MAX_BODY:
            return 413, {"ok": False, "error": "body too large"}
        raw = await reader.readexactly(length) if length else b""
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            return 400, {"ok": False, "error": "body is not JSON"}
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "body must be an object"}
        return self._route(method, path.split("?", 1)[0], body)

    def _route(self, method, path, body):
        dev = self.device
        gets = {
            "/health": lambda: {"ok": True,
                                "port": self.api_server.port if self.api_server else None,
                                "connections": self.api_server.connections if self.api_server else None},
            "/state": dev.snapshot,
            "/commands": lambda: dev.commands,
            "/sessions": lambda: dev.sessions,
        }
        posts = {
            "/commands/clear": lambda: dev.commands.clear(),
            "/panel_set": lambda: dev.panel_set(**body),
            "/latency": lambda: setattr(dev, "latency", float(body["seconds"])),
            "/drop_next": lambda: setattr(dev, "drop_next", int(body["n"])),
            "/disconnect": dev.disconnect_all,
            "/disconnect_after_receive": lambda: setattr(
                dev, "disconnect_after_receive", {"apply": bool(body.get("apply", True))}),
            "/stall": lambda: dev.stall(float(body["seconds"])),
            "/mcu_offline": lambda: dev.set_mcu_online(not bool(body.get("offline", True))),
            "/drift": lambda: dev.start_drift(float(body["interval"])),
        }
        table = gets if method == "GET" else posts if method == "POST" else None
        if table is None:
            return 405, {"ok": False, "error": "GET or POST only"}
        fn = table.get(path)
        if fn is None:
            other = posts if method == "GET" else gets
            if path in other:
                return 405, {"ok": False, "error": f"use {'POST' if method == 'GET' else 'GET'}"}
            return 404, {"ok": False, "error": "no such route"}
        try:
            result = fn()
        except (KeyError, ValueError, TypeError) as err:
            return 400, {"ok": False, "error": f"{type(err).__name__}: {err}"}
        if method == "GET":
            return 200, result
        return 200, {"ok": True}
