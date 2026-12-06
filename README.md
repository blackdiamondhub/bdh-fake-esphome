# bdh-fake-esphome

A fake ESPHome device for Black Diamond Hub tests. It is an ESPHome native-API **server**
that behaves like a real board, so hub and connector control tests never touch real hardware.

The first profile is `econet_hpwh`, modelled on the esphome-econet board on a Rheem ProTerra
heat pump water heater (milestone M3, "Control for Rheem").

## Status

0.1.0: the server, the `econet_hpwh` profile, the control side channel, the wheel and the image.

## What it does

- **Server:** plaintext native-API framing with the protobuf messages of the installed
  `aioesphomeapi` (CI runs the hub's pin and the latest release). It answers Hello, Authentication,
  DeviceInfo, ListEntities (entities and user services), SubscribeStates, Ping and Disconnect.
  Climate and Select commands change state; Switch, Button and user-service calls are logged and
  never applied.
- **Password (optional):** enforced per connection. Until a link sends the right password, only
  hello, auth, ping, device info and disconnect are answered; anything else closes the link, and a
  command sent that way is logged as `unauthenticated` and never applied. A wrong password gets
  `invalid_password` and the link closes.
- **Profile `econet_hpwh`:** device info, entities, services and initial states from a read-only
  dump of an esphome-econet v3.0.2 board on a Rheem ProTerra 80 gal (MAC and serial replaced,
  alarm text cleared). Behaviour (`behaviours.py`):
  - the setpoint is stored in whole °F (`round`, or `trunc` to test the other way), clamped to
    110–140 °F, and reported back in °C (49 °C -> 120 °F -> 48.89 °C);
  - Off is mode AUTO + custom preset `Off`, as the real board reports it. Presets
    (`custom_preset`) are the command path, as the connector uses;
  - raw climate `mode` commands are logged and ignored: the capture shows what the board reports,
    not what it does with mode OFF/AUTO. `sim_mode_transitions=True` (`--sim-mode-transitions`) is
    a simulator-only guess, off by default: mode OFF selects `Off`, mode AUTO restores the last
    preset;
  - the `mode` text sensor follows the preset (`Off: Disabled` as on the real board; other preset
    texts weren't observed, so they read as the preset name);
  - a command applies after `latency` seconds (default 2) and is then pushed, as the board relays
    to its MCU.
- **Command log:** every command message, logged the moment it arrives, with session, fields and
  outcome (`pending`, `applied`, `dropped`, `offline`, `ignored`, `unauthenticated`, `cancelled`
  when the server stopped first). Tests assert on it, including that it's empty.
- **Faults:** `drop_next`, `disconnect`, `disconnect_after_receive` (applied or not), `stall`
  (commands are still logged on receipt, but nothing is processed or answered, pings included,
  until it ends or `unstall()`), `mcu_offline`, tank `drift`, and `panel_set` (an external change;
  not a command).
- **Test barriers:** `device.pending_applies()` lists commands waiting out the latency and
  `device.release_pending()` applies them now, so tests don't time anything.
- **Shutdown:** `stop()` cancels stalled handlers, delayed applies (their commands end
  `cancelled`) and the drift task. A `ThreadedFakeServer` whose start fails (port in use) stops its
  thread before raising.

## Use

In-process (async):

```python
from bdh_fake_esphome import FakeDevice, FakeServer, load_profile

device = FakeDevice(load_profile("econet_hpwh"), latency=0.05)
async with FakeServer(device) as server:          # 127.0.0.1, a free port
    ...  # connect to server.port; device.commands is the write log
```

From synchronous tests (Django): `with ThreadedFakeServer(device) as srv:` and `srv.call(fn, ...)`
to run device operations on the server's loop; `srv.commands()` returns the log.

As a process or container:

```
FAKE_ESPHOME_TOKEN=... python -m bdh_fake_esphome --port 6053 --control-port 6080 --latency 2
docker run -e FAKE_ESPHOME_TOKEN=... -p 127.0.0.1:6053:6053 ghcr.io/blackdiamondhub/bdh-fake-esphome:0.1.0
```

The control channel (HTTP + `Authorization: Bearer <token>`, checked before anything else) binds
to loopback only: `ControlServer` refuses any other address unless `allow_remote=True`
(`--allow-remote-control`). Routes are listed in `bdh_fake_esphome/control.py`.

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
