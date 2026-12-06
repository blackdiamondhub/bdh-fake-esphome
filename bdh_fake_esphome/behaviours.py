"""Profile behaviours: how a board turns a command into state, beyond plain selects.

``econet_hpwh`` follows esphome-econet v3.0.2 on a Rheem ProTerra heat pump water heater:
- The setpoint is stored by the heater in whole °F. A °C target is converted to °F, rounded
  (``round``, or ``trunc`` to test the other way), clamped to the climate's visual range, stored,
  and reported back in °C (49 °C -> 120 °F -> 48.89 °C).
- Off is mode AUTO with the custom preset ``Off``; the climate's mode never reports OFF. These
  states are what a real board reports. The only command path conformance uses is the custom
  preset (``custom_preset=...``), the one the connector sends.
- Raw ``mode`` commands: the capture shows which states the board reports, not which transitions
  it makes when told mode OFF or AUTO. By default the fake logs them and ignores them (outcome
  ``ignored``). ``sim_mode_transitions=True`` (simulator-only, never seen on a real board) turns on
  a guess: mode OFF selects preset ``Off``; mode AUTO while Off restores the last non-Off preset.
- The ``mode`` text sensor follows the preset. ``Off`` reads ``Off: Disabled`` (seen on a real
  board). The other presets' texts were not seen on a real board; they read as the preset name.
- The action is OFF while the preset is Off, IDLE otherwise (assumed; the board isn't simulated
  thermally).
"""

from __future__ import annotations

import math


def c_to_f(c: float) -> float:
    return c * 9.0 / 5.0 + 32.0


def f_to_c(f: float) -> float:
    return (f - 32.0) * 5.0 / 9.0


class EconetHpwh:
    name = "econet_hpwh"
    handles = ("climate",)
    panel_types = ("ClimateInfo",)
    drift_sensors = ("upper_tank_temperature", "lower_tank_temperature")
    MODE_TEXT = {"Off": "Off: Disabled"}
    DEFAULT_ON_PRESET = "Heat Pump"

    def init(self, dev) -> dict:
        climate = dev.state["water_heater"]
        ent = dev.entities["water_heater"]
        preset = climate.get("custom_preset") or "Off"
        return {
            "target_f": round(c_to_f(climate["target_temperature"])),
            "min_f": round(c_to_f(ent["visual_min_temperature"])),
            "max_f": round(c_to_f(ent["visual_max_temperature"])),
            "last_on_preset": preset if preset != "Off" else self.DEFAULT_ON_PRESET,
        }

    def _to_f(self, dev, c: float) -> int:
        f = c_to_f(c)
        stored = round(f) if dev.rounding == "round" else math.trunc(f)
        return int(min(max(stored, dev.memory["min_f"]), dev.memory["max_f"]))

    def _climate_changes(self, dev, *, preset=None, target_f=None) -> list:
        from .device import Rejected

        ent = dev.entities["water_heater"]
        patch: dict = {}
        changes = []
        if preset is not None:
            if preset not in ent.get("supported_custom_presets", []):
                raise Rejected(f"preset {preset!r} is not supported")
            patch.update(custom_preset=preset, mode="AUTO",
                         action="OFF" if preset == "Off" else "IDLE")
            changes.append(("mode", {"state": self.MODE_TEXT.get(preset, preset)}))
        if target_f is not None:
            patch["target_temperature"] = f_to_c(target_f)
        return [("water_heater", patch)] + changes if patch else changes

    def plan(self, dev, kind, ent, fields):
        from .device import Rejected

        if ent["object_id"] != "water_heater":
            raise Rejected("only the water_heater climate is commandable")
        unsupported = set(fields) - {"mode", "target_temperature", "custom_preset"}
        if unsupported:
            raise Rejected(f"unsupported climate fields {sorted(unsupported)}")
        if not fields:
            raise Rejected("empty climate command")
        preset = fields.get("custom_preset")
        mode = fields.get("mode")
        if mode is not None:
            if not dev.sim_mode_transitions:
                raise Rejected("raw mode commands are not modelled (simulator-only: "
                               "sim_mode_transitions)")
            if mode not in ent.get("supported_modes", []):
                raise Rejected(f"mode {mode!r} is not supported")
            if preset is None:
                current = dev.state["water_heater"].get("custom_preset")
                if mode == "OFF":
                    preset = "Off"
                elif current == "Off":
                    preset = dev.memory["last_on_preset"]
        target_f = None
        if "target_temperature" in fields:
            target_f = self._to_f(dev, float(fields["target_temperature"]))
        changes = self._climate_changes(dev, preset=preset, target_f=target_f)

        def remember():
            if preset and preset != "Off":
                dev.memory["last_on_preset"] = preset
            if target_f is not None:
                dev.memory["target_f"] = target_f

        # Memory moves with the applied state, so wrap the changes in a marker the device applies.
        return _WithCallback(changes, remember)

    def panel(self, dev, ent, values):
        """``panel_set('water_heater', preset=..., target_f=..., target_c=...)``."""
        unknown = set(values) - {"preset", "target_f", "target_c"}
        if unknown:
            raise ValueError(f"unknown panel values {sorted(unknown)}")
        target_f = None
        if "target_f" in values:
            target_f = int(min(max(int(values["target_f"]), dev.memory["min_f"]), dev.memory["max_f"]))
        elif "target_c" in values:
            target_f = self._to_f(dev, float(values["target_c"]))
        preset = values.get("preset")
        changes = self._climate_changes(dev, preset=preset, target_f=target_f)
        if preset and preset != "Off":
            dev.memory["last_on_preset"] = preset
        if target_f is not None:
            dev.memory["target_f"] = target_f
        return changes


class _WithCallback(list):
    """A change list that also runs a callback when applied."""

    def __init__(self, changes, callback):
        super().__init__(changes)
        self.callback = callback


BEHAVIOURS = {"econet_hpwh": EconetHpwh}


def for_profile(profile: dict):
    name = profile.get("behaviour")
    if name is None and profile.get("device_info", {}).get("project_name", "").startswith(
            "esphome-econet"):
        name = "econet_hpwh"
    cls = BEHAVIOURS.get(name)
    return cls() if cls else None
