"""camp-tender: local RV telemetry and control gateway."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("camp-tender")
except PackageNotFoundError:  # running from a bare checkout
    __version__ = "0+unknown"
