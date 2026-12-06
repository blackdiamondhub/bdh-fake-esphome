"""Privacy guard: the packaged profile carries only synthetic identifiers."""

from __future__ import annotations

import json
import re
from importlib import resources

from bdh_fake_esphome import load_profile

SYNTHETIC_SERIAL = "FAKE0000000"
SYNTHETIC_MAC = "02:00:00:00:00:01"  # locally administered
MAC = re.compile(r"\b[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}\b")


def _raw():
    return resources.files("bdh_fake_esphome").joinpath("profiles/econet_hpwh.json").read_text()


def test_serial_is_pinned_to_the_synthetic_value():
    p = load_profile("econet_hpwh")
    serials = [s for s in p["states"] if s.get("object_id") == "serial_number"]
    assert [s["state"] for s in serials] == [SYNTHETIC_SERIAL]


def test_macs_are_synthetic_and_bluetooth_blank():
    info = load_profile("econet_hpwh")["device_info"]
    assert info["mac_address"] == SYNTHETIC_MAC
    assert info["bluetooth_mac_address"] == ""
    assert set(MAC.findall(_raw())) == {SYNTHETIC_MAC}


def test_no_text_state_looks_like_a_real_serial_or_address():
    p = load_profile("econet_hpwh")
    for s in p["states"]:
        value = s.get("state")
        if isinstance(value, str) and value != SYNTHETIC_SERIAL:
            assert not re.fullmatch(r"[A-Z0-9]{8,}", value), (s["object_id"], value)
            assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", value), s["object_id"]
    assert json.loads(_raw())["_source"].startswith("Read-only dump")
