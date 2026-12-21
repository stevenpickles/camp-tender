"""Shared pytest setup: which tests may run on this machine."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from tests.helpers.fakes import FakeClock

REPO = Path(__file__).resolve().parents[1]
REQUIRE_VCAN = "CAMP_TENDER_REQUIRE_VCAN"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "docker: starts a real mosquitto container; opt-in")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip, never deselect, so what did not run is always in the report."""
    chosen = config.getoption("-m") or ""
    for item in items:
        if item.get_closest_marker("hil") and "hil" not in chosen:
            item.add_marker(pytest.mark.skip(reason="needs CAN hardware: run with -m hil"))
        if item.get_closest_marker("docker") and "docker" not in chosen:
            item.add_marker(pytest.mark.skip(reason="opt-in: run with -m docker"))


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def vcan0() -> str:
    """The interface name, or a skip. CI sets the variable so it cannot pass by skipping."""
    present = sys.platform == "linux" and Path("/sys/class/net/vcan0").exists()
    if not present:
        reason = "vcan0 is missing (Linux: sudo ip link add dev vcan0 type vcan && ip link set up)"
        if os.environ.get(REQUIRE_VCAN) == "1":
            pytest.fail(f"{REQUIRE_VCAN}=1 but {reason}")
        pytest.skip(reason)
    return "vcan0"
