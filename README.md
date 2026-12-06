# bdh-fake-esphome

A fake ESPHome device for Black Diamond Hub tests. It is an ESPHome native-API **server**
that behaves like a real board, so hub and connector control tests never touch real hardware.

The first profile is `econet_hpwh`, modelled on the esphome-econet board on a Rheem ProTerra
heat pump water heater (milestone M3, "Control for Rheem").

## Status

Skeleton. The server, the `econet_hpwh` profile, the control side channel, the wheel and the
GHCR image land in the first feature PR.

## Planned shape

- **Server:** plaintext native-API framing, using the protobuf messages from
  `aioesphomeapi.api_pb2` at the hub's pinned `aioesphomeapi` version. It handles Hello, Authentication (`Connect`),
  DeviceInfo, ListEntities, SubscribeStates, Ping, Disconnect, and the Climate, Select, Button and
  Switch commands.
- **Profiles:** device info, entities, presets, ranges and options captured from a real board's
  read-only `list_entities_services`. A command changes state after a configurable latency and then
  pushes it, as the board does.
- **Control side channel** (HTTP, test-only, token): `panel_set` (an external change), `latency`,
  `drop_next`, `disconnect`, `stall`, `mcu_offline`, and `GET /commands`, a log of every command
  message received. Tests assert on that log, including that it is empty.
- **Deliverables:** a wheel (GitHub release) for in-process use in tests, and
  `ghcr.io/blackdiamondhub/bdh-fake-esphome:<version>` for stack-e2e and the builder.mi rehearsal.

## Safety

This repo exists so nothing under test ever writes to a real device. It never connects out; it
only listens. Configs and tests here must not name a real device's address (a test enforces this).

## Development

Builds and tests run in CI and on builder.mi.

```
pip install -e .[test]
python -m pytest
```

## License

MIT
