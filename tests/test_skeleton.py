"""Skeleton checks: the package imports, the protocol messages the server will use exist at the
pinned aioesphomeapi, and nothing in the repo names a real device's address."""

import pathlib
import re

import bdh_fake_esphome

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Messages the fake must speak (README, "Planned shape").
MESSAGES = (
    "HelloRequest", "HelloResponse", "AuthenticationRequest", "AuthenticationResponse",
    "ListEntitiesBinarySensorResponse", "BinarySensorStateResponse",
    "DeviceInfoRequest", "DeviceInfoResponse", "ListEntitiesRequest", "ListEntitiesDoneResponse",
    "ListEntitiesClimateResponse", "ListEntitiesSelectResponse", "ListEntitiesButtonResponse",
    "ListEntitiesSwitchResponse", "ListEntitiesSensorResponse", "ListEntitiesTextSensorResponse",
    "SubscribeStatesRequest", "ClimateStateResponse", "SelectStateResponse", "SwitchStateResponse",
    "SensorStateResponse", "TextSensorStateResponse", "ClimateCommandRequest",
    "SelectCommandRequest", "ButtonCommandRequest", "SwitchCommandRequest",
    "PingRequest", "PingResponse", "DisconnectRequest", "DisconnectResponse",
)

# Private LAN ranges used at the BDH sites. A fake must never be pointed at, or name, a real board.
REAL_ADDRESS = re.compile(r"\b192\.168\.(1|10)\.\d{1,3}\b")
SKIP_DIRS = {".git", "__pycache__", "build", "dist", ".venv"}


def test_version():
    assert bdh_fake_esphome.__version__


def test_protocol_messages_exist():
    from aioesphomeapi import api_pb2

    missing = [name for name in MESSAGES if not hasattr(api_pb2, name)]
    assert not missing, f"aioesphomeapi.api_pb2 lacks {missing}"


def test_no_real_device_addresses():
    hits = []
    for path in ROOT.rglob("*"):
        if path.is_dir() or SKIP_DIRS.intersection(path.relative_to(ROOT).parts):
            continue
        if path.suffix not in {".py", ".json", ".yml", ".yaml", ".toml", ".md", ".txt", ".cfg"}:
            continue
        if path == pathlib.Path(__file__).resolve():
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if REAL_ADDRESS.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{n}")
    assert not hits, f"real LAN addresses found: {hits}"
