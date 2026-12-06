"""``python -m bdh_fake_esphome``: run a fake board and its control channel.

The control token comes from the environment variable named by ``--token-env``
(default ``FAKE_ESPHOME_TOKEN``) and is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys

from . import __version__
from .control import ControlServer, is_loopback
from .device import FakeDevice
from .profile import load_profile, profile_names
from .server import FakeServer


def parse(argv=None):
    p = argparse.ArgumentParser(prog="bdh-fake-esphome", description=__doc__)
    p.add_argument("--profile", default="econet_hpwh",
                   help=f"packaged profile ({', '.join(profile_names())}) or a JSON path")
    p.add_argument("--host", default="127.0.0.1", help="native API bind address")
    p.add_argument("--port", type=int, default=6053)
    p.add_argument("--password", default=None, help="legacy API password (default: none)")
    p.add_argument("--control-host", default="127.0.0.1")
    p.add_argument("--control-port", type=int, default=6080)
    p.add_argument("--allow-remote-control", action="store_true",
                   help="allow a non-loopback control bind (containers on a private test network)")
    p.add_argument("--token-env", default="FAKE_ESPHOME_TOKEN")
    p.add_argument("--latency", type=float, default=2.0)
    p.add_argument("--rounding", choices=("round", "trunc"), default="round")
    p.add_argument("--sim-mode-transitions", action="store_true",
                   help="simulator-only: raw climate mode OFF/AUTO change the preset (never seen "
                        "on a real board; off by default)")
    p.add_argument("--drift", type=float, default=0.0, help="tank drift interval, s (0 = off)")
    p.add_argument("--version", action="version", version=__version__)
    return p.parse_args(argv)


async def run(args):
    token = os.environ.get(args.token_env, "")
    if not token:
        sys.exit(f"set {args.token_env} to the control token")
    if not is_loopback(args.control_host) and not args.allow_remote_control:
        sys.exit("the control channel binds to loopback unless --allow-remote-control is given")
    device = FakeDevice(load_profile(args.profile), latency=args.latency, rounding=args.rounding,
                        sim_mode_transitions=args.sim_mode_transitions)
    api = await FakeServer(device, args.host, args.port, args.password).start()
    try:
        control = await ControlServer(device, token, args.control_host, args.control_port, api,
                                      allow_remote=args.allow_remote_control).start()
    except BaseException:
        await api.stop()
        raise
    device.start_drift(args.drift)
    logging.info("fake %s: native API %s:%s, control %s:%s", args.profile, args.host, api.port,
                 args.control_host, control.port)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    await stop.wait()
    await control.stop()
    await api.stop()


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run(parse(argv)))


if __name__ == "__main__":
    main()
