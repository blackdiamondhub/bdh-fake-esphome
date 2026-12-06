"""Profiles: device info, entities, services and initial states captured from a real board.

A profile is JSON in ``profiles/<name>.json`` with model-shaped dicts (``aioesphomeapi.model``
field names and enum names). ``to_proto`` turns them into the protobuf messages the server sends.
"""

from __future__ import annotations

import copy
import json
import os
from importlib import resources

from aioesphomeapi import api_pb2
from google.protobuf.descriptor import FieldDescriptor

INFO_TO_LIST = {
    "BinarySensorInfo": "ListEntitiesBinarySensorResponse",
    "SensorInfo": "ListEntitiesSensorResponse",
    "SwitchInfo": "ListEntitiesSwitchResponse",
    "ButtonInfo": "ListEntitiesButtonResponse",
    "TextSensorInfo": "ListEntitiesTextSensorResponse",
    "ClimateInfo": "ListEntitiesClimateResponse",
    "SelectInfo": "ListEntitiesSelectResponse",
}
STATE_TO_PROTO = {
    "BinarySensorState": "BinarySensorStateResponse",
    "SensorState": "SensorStateResponse",
    "SwitchState": "SwitchStateResponse",
    "TextSensorState": "TextSensorStateResponse",
    "ClimateState": "ClimateStateResponse",
    "SelectState": "SelectStateResponse",
}
INFO_TO_STATE = {
    "BinarySensorInfo": "BinarySensorState",
    "SensorInfo": "SensorState",
    "SwitchInfo": "SwitchState",
    "TextSensorInfo": "TextSensorState",
    "ClimateInfo": "ClimateState",
    "SelectInfo": "SelectState",
}


def profile_names() -> list[str]:
    folder = resources.files("bdh_fake_esphome") / "profiles"
    return sorted(p.name[:-5] for p in folder.iterdir() if p.name.endswith(".json"))


def load_profile(name: str) -> dict:
    """Load a packaged profile by name, or a JSON file by path."""
    if os.sep in name or name.endswith(".json"):
        with open(name, encoding="utf-8") as fh:
            return json.load(fh)
    path = resources.files("bdh_fake_esphome") / "profiles" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _enum_value(enum_desc, name: str) -> int:
    names = [v.name for v in enum_desc.values]
    if name in names:
        return enum_desc.values_by_name[name].number
    prefix = os.path.commonprefix(names)
    prefix = prefix[: prefix.rfind("_") + 1]
    full = prefix + name
    if full in enum_desc.values_by_name:
        return enum_desc.values_by_name[full].number
    raise KeyError(f"{enum_desc.name} has no value {name!r}")


def enum_name(enum_desc, number: int) -> str:
    """The model-style (prefix-stripped) name of an enum value."""
    names = [v.name for v in enum_desc.values]
    prefix = os.path.commonprefix(names)
    prefix = prefix[: prefix.rfind("_") + 1]
    return enum_desc.values_by_number[number].name[len(prefix):]


def fill(msg, data: dict, unknown: list | None = None):
    """Set ``msg`` fields from a model-shaped dict. Names the proto lacks go to ``unknown``."""
    for name, value in data.items():
        field = msg.DESCRIPTOR.fields_by_name.get(name)
        if field is None:
            if unknown is not None and name not in ("type", "object_id_only"):
                unknown.append(name)
            continue
        repeated = field.is_repeated if hasattr(field, "is_repeated") else (
            field.label == FieldDescriptor.LABEL_REPEATED)
        if field.type == FieldDescriptor.TYPE_MESSAGE:
            if repeated:
                for item in value or []:
                    fill(getattr(msg, name).add(), item, unknown)
            elif value:
                fill(getattr(msg, name), value, unknown)
            continue
        if field.type == FieldDescriptor.TYPE_ENUM:
            if repeated:
                getattr(msg, name).extend(_enum_value(field.enum_type, v) for v in value)
            else:
                setattr(msg, name, _enum_value(field.enum_type, value)
                        if isinstance(value, str) else int(value))
            continue
        if value is None:
            continue
        if repeated:
            getattr(msg, name).extend(value)
        else:
            setattr(msg, name, value)
    return msg


def to_proto(proto_name: str, data: dict, unknown: list | None = None):
    return fill(getattr(api_pb2, proto_name)(), data, unknown)


def clone(profile: dict) -> dict:
    return copy.deepcopy(profile)
