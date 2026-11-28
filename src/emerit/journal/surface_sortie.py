# SPDX-License-Identifier: GPL-3.0-or-later
"""Native evidence that a surface vehicle is still on the same physical sortie."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

ENDS = frozenset(
    {
        "DockSRV",
        "SRVDestroyed",
        "Died",
        "FSDJump",
        "CarrierJump",
        "SupercruiseEntry",
        "Docked",
        "Undocked",
        "LeaveBody",
        "ShipyardSwap",
        "ShipyardNew",
        "Disembark",
        "ClearSavedGame",
        "NewCommander",
    }
)
EVENTS = ENDS | {"LaunchSRV", "LoadGame", "Shutdown", "Location"}


@dataclass(frozen=True, slots=True)
class Ride:
    vehicle: str
    scope: str | None
    launched_at: str | None = None
    address: int | None = None
    body: str | None = None
    body_id: int | None = None
    active: bool = False
    loaded: bool = False
    segment_at: str | None = None

    def accepts(self, scope: str | None, address: int | None, body: str) -> bool:
        return (
            self.active
            and self.scope == scope
            and address is not None
            and self.address == address
            and self.body in (None, body)
        )

    def interval(self, scope: str | None, address: int | None, body: str) -> tuple[str, ...]:
        if self.launched_at and self.segment_at and self.accepts(scope, address, body):
            return self.launched_at, self.segment_at
        return ()


def observe(
    ride: Ride | None,
    event: str,
    stamp: str,
    data: dict[str, Any],
    scope: str | None,
    address: int | None,
    launch_body: str | None,
    mines: Callable[[str], bool],
) -> Ride | None:
    if ride is not None and ride.scope != scope:
        ride = None
    if event in ENDS:
        return None
    if event == "LaunchSRV":
        vehicle = str(data.get("SRVType") or "").strip().lower()
        if not vehicle or not mines(vehicle) or data.get("PlayerControlled") is False:
            return None
        body = launch_body or data.get("Body")
        body_id = data.get("BodyID") if data.get("Body") == body else None
        return Ride(
            vehicle,
            scope,
            stamp,
            address,
            body,
            body_id if type(body_id) is int else None,
            active=True,
            segment_at=stamp,
        )
    if event == "Shutdown":
        return replace(ride, active=False, loaded=False, segment_at=None) if ride else None
    if event == "LoadGame":
        vehicle = str(data.get("Ship") or "").strip().lower()
        if not vehicle or not mines(vehicle):
            return None
        if ride and ride.vehicle == vehicle:
            return replace(ride, active=False, loaded=True, segment_at=None)
        return Ride(vehicle, scope, loaded=True)
    if event != "Location" or ride is None:
        return ride
    if not ride.active and not ride.loaded:
        return None
    address = data.get("SystemAddress")
    body, body_id = data.get("Body"), data.get("BodyID")
    if (
        data.get("InSRV") is not True
        or data.get("Docked") is not False
        or type(address) is not int
        or not isinstance(body, str)
        or not body.strip()
        or data.get("BodyType") not in (None, "Planet")
    ):
        return None
    body_id = body_id if type(body_id) is int else None
    if ride.address == address and ride.body == body and (ride.body_id is None or body_id in (None, ride.body_id)):
        return replace(
            ride,
            body_id=body_id if body_id is not None else ride.body_id,
            active=True,
            loaded=False,
            segment_at=ride.segment_at if ride.active else stamp,
        )
    if ride.loaded:
        return Ride(ride.vehicle, scope, address=address, body=body, body_id=body_id, active=True)
    return None
