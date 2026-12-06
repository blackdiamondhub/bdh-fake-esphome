"""A fake ESPHome native-API device for Black Diamond Hub tests.

    from bdh_fake_esphome import FakeDevice, FakeServer, ThreadedFakeServer, load_profile
"""

__version__ = "0.1.0"

from .control import ControlServer  # noqa: E402
from .device import FakeDevice, Rejected  # noqa: E402
from .profile import load_profile, profile_names  # noqa: E402
from .server import FakeServer, ThreadedFakeServer  # noqa: E402

__all__ = ["ControlServer", "FakeDevice", "FakeServer", "Rejected", "ThreadedFakeServer",
           "load_profile", "profile_names", "__version__"]