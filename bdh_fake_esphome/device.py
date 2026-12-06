"""The fake device: entity state, command handling, faults and the command log.

Everything here runs on one asyncio loop (the server's). Use ``ThreadedFakeServer`` to drive it
from synchronous test code.
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Callable

from . import behaviours
from .profile import INFO_TO_STATE, STATE_TO_PROTO, clone, enum_name, to_proto

# Command fields a ClimateCommandRequest can carry; each has a ``has_<name>`` flag.
CLIMATE_FIELDS = ("mode", "target_temperature", "target_temperature_low", "target_temperature_high",
                  "fan_mode", "swing_mode", "custom_fan_mode", "preset", "custom_preset",
                  "target_humidity")


class Rejected(Exception):
    """The board would ignore this command (unknown option, unsupported field)."""


def command_fields(msg) -> tuple[str, int | None, dict]:
    """``(kind, entity_key, fields)`` for any command message, enums by model name."""
    name = type(msg).__name__
    desc = msg.DESCRIPTOR
    if name == "ClimateCommandRequest":
        fields = {}
        for f in CLIMATE_FIELDS:
            if f in desc.fields_by_name and getattr(msg, f"has_{f}", False):
                value = getattr(msg, f)
                fd = desc.fields_by_name[f]
                fields[f] = enum_name(fd.enum_type, value) if fd.enum_type else value
        return "climate", msg.key, fields
    if name == "SelectCommandRequest":
        return "select", msg.key, {"state": msg.state}
    if name == "SwitchCommandRequest":
        return "switch", msg.key, {"state": msg.state}
    if name == "ButtonCommandRequest":
        return "button", msg.key, {}
    if name == "ExecuteServiceRequest":
        args = []
        for a in msg.args:
            args.append({f.name: v for f, v in a.ListFields()})
        return "execute_service", msg.key, {"args": args}
    kind = name[: -len("CommandRequest")].lower() if name.endswith("CommandRequest") else name
    key = getattr(msg, "key", None)
    return kind, key, {f.name: v for f, v in msg.ListFields() if f.name != "key"}


class FakeDevice:
    """A board built from a profile.

    ``latency`` is the delay between receiving a command and applying and pushing it (the board
    relays to its MCU over RS-485). ``rounding`` is how a °C target becomes the stored whole °F:
    ``round`` or ``trunc``.
    """

    def __init__(self, profile: dict, *, latency: float = 2.0, rounding: str = "round",
                 seed: int = 0):
        if rounding not in ("round", "trunc"):
            raise ValueError("rounding must be 'round' or 'trunc'")
        self.profile = clone(profile)
        self.latency = float(latency)
        self.rounding = rounding
        self.entities = {e["object_id"]: e for e in self.profile["entities"]}
        self.by_key = {e["key"]: e for e in self.profile["entities"]}
        self.services = {s["key"]: s for s in self.profile.get("services", [])}
        self.state: dict[str, dict] = {}
        for s in self.profile["states"]:
            s = dict(s)
            self.state[s.pop("object_id", None) or self.by_key[s["key"]]["object_id"]] = s
        self.behaviour = behaviours.for_profile(self.profile)
        self.memory: dict = self.behaviour.init(self) if self.behaviour else {}
        # Logs and faults.
        self.commands: list[dict] = []
        self.panel_log: list[dict] = []
        self.sessions: list[dict] = []
        self.drop_next = 0
        self.disconnect_after_receive: dict | None = None
        self.mcu_online = True
        self.stalled_until = 0.0
        # Wiring to the server.
        self._listeners: set[Callable[[object], None]] = set()
        self._disconnectors: set[Callable[[], None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._seq = 0
        self._rng = random.Random(seed)
        self._drift_task: asyncio.Task | None = None

    # -- wiring ---------------------------------------------------------------------------------

    def bind_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def add_listener(self, fn):
        self._listeners.add(fn)

    def remove_listener(self, fn):
        self._listeners.discard(fn)

    def add_disconnector(self, fn):
        self._disconnectors.add(fn)

    def remove_disconnector(self, fn):
        self._disconnectors.discard(fn)

    def new_session(self, peer) -> int:
        sid = len(self.sessions) + 1
        self.sessions.append({"session": sid, "peer": str(peer), "opened_at": time.time(),
                              "client_info": None, "closed_at": None})
        return sid

    def close_session(self, sid: int):
        self.sessions[sid - 1]["closed_at"] = time.time()

    @property
    def stalled(self) -> bool:
        return time.monotonic() < self.stalled_until

    async def wait_unstalled(self):
        while self.stalled:
            await asyncio.sleep(max(0.0, self.stalled_until - time.monotonic()))

    # -- protos ---------------------------------------------------------------------------------

    def device_info_proto(self):
        return to_proto("DeviceInfoResponse", self.profile["device_info"])

    def entity_protos(self):
        from .profile import INFO_TO_LIST
        out = [to_proto(INFO_TO_LIST[e["type"]], e) for e in self.profile["entities"]]
        out += [to_proto("ListEntitiesServicesResponse", s) for s in self.profile.get("services", [])]
        return out

    def state_proto(self, object_id: str):
        s = self.state[object_id]
        return to_proto(STATE_TO_PROTO[s["type"]], s)

    def state_protos(self):
        return [self.state_proto(oid) for oid in self.state]

    # -- state changes --------------------------------------------------------------------------

    def _set(self, object_id: str, patch: dict):
        s = self.state.get(object_id)
        if s is None:
            ent = self.entities[object_id]
            s = {"type": INFO_TO_STATE[ent["type"]], "key": ent["key"], "device_id": 0}
            self.state[object_id] = s
        changed = any(s.get(k) != v for k, v in patch.items())
        s.update(patch)
        if "state" in patch and "missing_state" in s:
            s["missing_state"] = False
        if changed:
            msg = self.state_proto(object_id)
            for fn in list(self._listeners):
                fn(msg)

    def _apply(self, changes: list[tuple[str, dict]]):
        for object_id, patch in changes:
            self._set(object_id, patch)
        callback = getattr(changes, "callback", None)
        if callback:
            callback()

    def _plan(self, kind: str, ent: dict | None, fields: dict) -> list[tuple[str, dict]]:
        """The state changes a command would make; raises ``Rejected`` when the board ignores it."""
        if ent is None:
            raise Rejected("unknown entity key")
        if self.behaviour and kind in self.behaviour.handles:
            return self.behaviour.plan(self, kind, ent, fields)
        if kind == "select":
            if fields["state"] not in ent.get("options", []):
                raise Rejected(f"{fields['state']!r} is not an option")
            return [(ent["object_id"], {"state": fields["state"]})]
        raise Rejected(f"{kind} commands are logged and ignored")

    def receive_command(self, session: int, msg) -> bool:
        """Log and handle one command message. Returns True when the link must drop now."""
        kind, key, fields = command_fields(msg)
        if kind == "execute_service":
            ent = None
            object_id = self.services.get(key, {}).get("name")
        else:
            ent = self.by_key.get(key)
            object_id = ent["object_id"] if ent else None
        self._seq += 1
        entry = {"seq": self._seq, "at": time.time(), "session": session, "kind": kind,
                 "key": key, "object_id": object_id, "fields": fields, "outcome": "pending",
                 "applied_at": None, "note": None}
        self.commands.append(entry)

        drop_link = False
        apply = True
        if self.disconnect_after_receive is not None:
            apply = bool(self.disconnect_after_receive.get("apply", True))
            self.disconnect_after_receive = None
            drop_link = True
            entry["note"] = "link dropped after receive"
        if self.drop_next > 0:
            self.drop_next -= 1
            entry["outcome"] = "dropped"
            return drop_link
        if not apply:
            entry["outcome"] = "dropped"
            return drop_link
        if not self.mcu_online:
            entry["outcome"] = "offline"
            return drop_link
        if kind == "execute_service":
            entry["outcome"] = "ignored"
            entry["note"] = "services are logged and never run"
            return drop_link
        try:
            changes = self._plan(kind, ent, fields)
        except Rejected as err:
            entry["outcome"] = "ignored"
            entry["note"] = str(err)
            return drop_link

        def apply_now():
            if not self.mcu_online:
                entry["outcome"] = "offline"
                return
            self._apply(changes)
            entry["outcome"] = "applied"
            entry["applied_at"] = time.time()

        if self.latency <= 0 or self._loop is None:
            apply_now()
        else:
            self._loop.call_later(self.latency, apply_now)
        return drop_link

    # -- side-channel operations ----------------------------------------------------------------

    def panel_set(self, object_id: str, **values):
        """An external change, as if made at the heater's panel. Applies at once; not a command."""
        ent = self.entities.get(object_id)
        if ent is None:
            raise KeyError(object_id)
        if self.behaviour and ent["type"] in self.behaviour.panel_types:
            changes = self.behaviour.panel(self, ent, values)
        else:
            if set(values) != {"state"}:
                raise ValueError("panel_set takes state=<value> for this entity")
            changes = [(object_id, {"state": values["state"]})]
        self._apply(changes)
        self.panel_log.append({"at": time.time(), "object_id": object_id, "values": values})

    def set_mcu_online(self, online: bool):
        self.mcu_online = bool(online)
        ent = self.entities.get("microcontroller_connected")
        if ent is not None:
            self._set("microcontroller_connected", {"state": self.mcu_online})

    def stall(self, seconds: float):
        """Stop answering anything (pings included) for ``seconds``; messages queue."""
        self.stalled_until = time.monotonic() + float(seconds)

    def disconnect_all(self):
        for fn in list(self._disconnectors):
            fn()

    def start_drift(self, interval: float):
        """Random-walk the tank temperatures every ``interval`` seconds (0 stops it)."""
        if self._drift_task:
            self._drift_task.cancel()
            self._drift_task = None
        if interval > 0 and self.behaviour:
            self._drift_task = self._loop.create_task(self._drift(interval))

    async def _drift(self, interval: float):
        while True:
            await asyncio.sleep(interval)
            for oid in self.behaviour.drift_sensors:
                if oid in self.state:
                    value = float(self.state[oid].get("state") or 0.0)
                    self._set(oid, {"state": round(value + self._rng.uniform(-0.2, 0.2), 3)})

    def snapshot(self) -> dict:
        return {oid: {k: v for k, v in s.items() if k not in ("device_id",)}
                for oid, s in self.state.items()}


__all__ = ["FakeDevice", "Rejected", "command_fields"]
