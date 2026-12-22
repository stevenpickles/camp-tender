"""The M1B three-node bench as a test. Skipped unless selected with ``-m hil``.

TRANSMITS on the bench bus. Neither HAT channel nor the Leaf may be connected to the coach.

    CAMP_TENDER_HIL_LEAF=can2 CAMP_TENDER_HIL_ACK=<the phrase in kvaser_harness.BENCH_ACK> \\
        uv run pytest -m hil

Before running, as root: Leaf and ``can1`` up in normal mode, ``can0`` up listen-only, all at
250 kbit/s with restart-ms 0, and both HAT 120-ohm jumpers on. Stop the gateway: the test takes
the can0 lock, as the gateway does, and refuses while the gateway holds it.
"""

from __future__ import annotations

import os

import pytest

from tests.hil.kvaser_harness import (
    Backend,
    HarnessConfig,
    check_link,
    listener_bus,
    open_bus,
    read_link,
    three_node_check,
)

pytestmark = pytest.mark.hil


def test_leaf_to_listen_only_can0() -> None:
    leaf = os.environ.get("CAMP_TENDER_HIL_LEAF")
    if not leaf:
        pytest.fail("set CAMP_TENDER_HIL_LEAF to the Leaf's SocketCAN interface")
    check_link(HarnessConfig(Backend.SOCKETCAN, "can0"), read_link("can0"))
    config = HarnessConfig(
        Backend.SOCKETCAN, leaf, silent=False, bench_ack=os.environ.get("CAMP_TENDER_HIL_ACK")
    )
    with listener_bus("can0") as listener, open_bus(config) as bus:
        result = three_node_check(bus, listener, count=1000)
    assert result.passed, result
