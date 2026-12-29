"""The gateway, allowed to switch the pretend lights. For the mock coach only.

Everything between the API and the bus is the real code: tickets, the gatekeeper, the
identity check just before the frame, and the block on real interfaces. Three things differ,
and each is something the real gateway does not have:

- a type map that says the mock's made-up light type is a relay;
- an allowlist that names the pretend lights;
- an encoder. The real gateway's only encoder refuses everything.

It opens the bus for sending. Two locks keep that to a virtual bus: ``require_virtual``
here, and the gateway's own block (``TransmitBlockedError``), which M5 may relax. Nothing in
the gateway package imports this module.

NOT FOR THE COACH. The addresses, type and product ID are made up, the frame is unverified,
and there is no login exchange. TODO(M3), TODO(M5): the real ones come from captures and
their own review, not from here.
"""

from __future__ import annotations

from camp_tender import main
from camp_tender.config import Settings
from camp_tender.drivers.ids_can import IdsCanDriver, SocketCanBus
from camp_tender.models import (
    AllowlistEntry,
    CommandAction,
    DeviceClass,
    NodeDescriptor,
    NodeIdentity,
    SafetyClass,
)
from camp_tender.protocol.ids_can_codec import CanFrame, NodeInventory

from mock_coach.can_nodes import LIGHT_TYPE, MADE_UP_PRODUCT, NODES, require_virtual
from mock_coach.model import LIGHTS

MOCK_GATEWAY_ADDRESS = 0xF1
"""Made up, like every address here. TODO(M3)"""

DEVICE_CLASSES = {LIGHT_TYPE: DeviceClass.LATCHING_RELAY}


def _light(logical_device_id: str, node: str) -> AllowlistEntry:
    return AllowlistEntry(
        logical_device_id=logical_device_id,
        safety_class=SafetyClass.LIGHTING,
        identity=NodeIdentity(
            product_id=MADE_UP_PRODUCT,
            product_instance=0,
            device_type_raw=LIGHT_TYPE,
            device_class=DEVICE_CLASSES[LIGHT_TYPE],
            function_name=NODES[node].function,
            device_instance=0,
            function_instance=1,
        ),
        actions=frozenset({CommandAction.TURN_ON, CommandAction.TURN_OFF}),
        enabled=True,
    )


ALLOWLIST = tuple(_light(f"light.{node.removeprefix('light_')}", node) for node in LIGHTS)


class MockLightEncoder:
    """Not for the coach: for pretend lights that obey without a login. TODO(M5)

    The frame is a relay command as IDS-CAN.md, "Commands", describes it.
    # VERIFY_FROM_M3_CAPTURE
    """

    def encode(
        self, node: NodeDescriptor, action: CommandAction, brightness: int | None
    ) -> CanFrame:
        if action not in (CommandAction.TURN_ON, CommandAction.TURN_OFF) or brightness is not None:
            raise ValueError(f"the mock lights cannot {action.value}")
        command = 130  # MessageType.COMMAND  # VERIFY_FROM_M3_CAPTURE
        can_id = (
            (command & 0x1C) << 24
            | MOCK_GATEWAY_ADDRESS << 18
            | (command & 0x03) << 16
            | node.address << 8
            | int(action is CommandAction.TURN_ON)
        )
        return CanFrame(arbitration_id=can_id, is_extended=True, data=b"", rx_monotonic=0.0)


class MockGateway(main.Gateway):
    mock = True

    def __init__(self, settings: Settings, allowlist: tuple[AllowlistEntry, ...]) -> None:
        if allowlist:
            raise ValueError("the mock gateway has its own allowlist and takes no other")
        super().__init__(settings, ALLOWLIST)

    def _make_inventory(self) -> NodeInventory:
        return NodeInventory(device_classes=DEVICE_CLASSES)

    def _open_bus(self) -> SocketCanBus:
        interface = self._settings.can_interface
        require_virtual(interface)
        return SocketCanBus(interface, listen_only=False)

    def _make_can(self) -> IdsCanDriver:
        settings = self._settings
        return IdsCanDriver(
            bus_factory=self._open_bus,
            inventory=self.inventory,
            gatekeeper=self.gatekeeper,
            sink=self._on_sample,
            on_link=self._on_link,
            lock_path=settings.can_lock_path,
            listen_only=False,
            encoder=MockLightEncoder(),
        )


if __name__ == "__main__":
    main.run(MockGateway)
