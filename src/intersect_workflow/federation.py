"""System-of-Systems (SoS) Federation, Resource Contention & Chain-of-Custody (Sprint 3).

Implements the INTERSECT System-of-Systems (SoS) and Integrated Research Infrastructure
(IRI) architectural patterns:
- FacilityNode & FederatedSystemOfSystemsRouter: Connects multiple autonomous facility
  event buses (e.g., ACL Chemical Lab, X-Ray Beamline Facility, HPC Compute Enclave)
  with cross-facility message routing and provenance headers.
- ResourceContentionScheduler: Priority/FIFO async mutex lease manager ensuring
  concurrent Multi-Experiment Workflows safely share physical instruments, robots,
  and actuators without hardware collisions.
- SampleChainOfCustodyLedger: Tracks physical sample creation, robotic aliquot
  splitting (parent -> child lineage), cross-instrument transfers, and archival.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from .hardware import HardwareRegistry
from .microservices import DistributedHardwareRegistry, IntersectEventBus, IntersectMessage
from .models import utc_now


@dataclass
class FacilityNode:
    """Represents an autonomous facility or administrative domain in an INTERSECT SoS."""

    facility_id: str
    name: str
    site_location: str
    event_bus: IntersectEventBus
    registry: HardwareRegistry
    capabilities: List[str] = field(default_factory=list)


class FederatedSystemOfSystemsRouter:
    """Routes INTERSECT messages and capability invocations across federated facilities."""

    def __init__(self) -> None:
        self.facilities: Dict[str, FacilityNode] = {}
        self.component_to_facility: Dict[str, str] = {}
        self.routed_messages: List[IntersectMessage] = []
        self._unsubscribers: List[Callable[[], None]] = []

    def register_facility(self, facility: FacilityNode) -> None:
        """Register a FacilityNode and index all its hardware capabilities."""
        self.facilities[facility.facility_id] = facility
        for inst_id in facility.registry.instruments:
            self.component_to_facility[inst_id] = facility.facility_id
        for rob_id in facility.registry.robots:
            self.component_to_facility[rob_id] = facility.facility_id
        for act_id in facility.registry.actuators:
            self.component_to_facility[act_id] = facility.facility_id
        for sens_id in facility.registry.sensors:
            self.component_to_facility[sens_id] = facility.facility_id

    def bridge_telemetry_to_hub(self, hub_bus: IntersectEventBus) -> None:
        """Forward all facility capability telemetry and lifecycle events to a central hub bus."""
        for fac_id, fac in self.facilities.items():
            if fac.event_bus is hub_bus:
                continue

            async def _forward(msg: IntersectMessage, _fid: str = fac_id) -> None:
                if msg.headers.get("federated_from"):
                    return
                bridged = IntersectMessage(
                    topic=msg.topic,
                    kind=msg.kind,
                    sender_id=msg.sender_id,
                    payload=dict(msg.payload),
                    message_id=msg.message_id,
                    correlation_id=msg.correlation_id,
                    reply_to=msg.reply_to,
                    timestamp=msg.timestamp,
                    headers={**msg.headers, "federated_from": _fid},
                )
                self.routed_messages.append(bridged)
                await hub_bus.publish(bridged)

            unsub = fac.event_bus.subscribe(f"{fac.event_bus.namespace}.*", _forward)
            self._unsubscribers.append(unsub)

    def build_federated_registry(self, hub_bus: IntersectEventBus) -> DistributedHardwareRegistry:
        """Compose a unified DistributedHardwareRegistry across all federated facilities."""
        combined = HardwareRegistry()
        for fac in self.facilities.values():
            for act in fac.registry.actuators.values():
                combined.register_actuator(act)
            for sens in fac.registry.sensors.values():
                combined.register_sensor(sens)
            for inst in fac.registry.instruments.values():
                combined.register_instrument(inst)
            for rob in fac.registry.robots.values():
                combined.register_robot(rob)
        return DistributedHardwareRegistry(bus=hub_bus, underlying_registry=combined)


@dataclass
class ResourceLease:
    """Record of an exclusive lock/lease on a physical instrument, robot, or actuator."""

    lease_id: str
    resource_id: str
    holder_id: str
    priority: int
    acquired_at: datetime = field(default_factory=utc_now)
    released_at: Optional[datetime] = None
    active: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "resource_id": self.resource_id,
            "holder_id": self.holder_id,
            "priority": self.priority,
            "acquired_at": self.acquired_at.isoformat(),
            "released_at": self.released_at.isoformat() if self.released_at else None,
            "active": self.active,
        }


class ResourceContentionScheduler:
    """Priority-aware async mutex scheduler preventing concurrent hardware collisions."""

    def __init__(self) -> None:
        self._locks: Dict[str, asyncio.Lock] = {}
        self._active_leases: Dict[str, ResourceLease] = {}
        self.lease_history: List[ResourceLease] = []
        self.contention_waits: int = 0

    def _get_lock(self, resource_id: str) -> asyncio.Lock:
        if resource_id not in self._locks:
            self._locks[resource_id] = asyncio.Lock()
        return self._locks[resource_id]

    async def acquire(
        self,
        resource_id: str,
        holder_id: str,
        priority: int = 1,
        timeout_s: float = 10.0,
    ) -> ResourceLease:
        """Acquire exclusive lease on resource_id; waits if another workflow holds it."""
        lock = self._get_lock(resource_id)
        if lock.locked():
            self.contention_waits += 1
        await asyncio.wait_for(lock.acquire(), timeout=timeout_s)
        lease = ResourceLease(
            lease_id=str(uuid.uuid4()),
            resource_id=resource_id,
            holder_id=holder_id,
            priority=priority,
        )
        self._active_leases[resource_id] = lease
        self.lease_history.append(lease)
        return lease

    def release(self, lease: ResourceLease) -> None:
        """Release an active resource lease."""
        if not lease.active:
            return
        lease.active = False
        lease.released_at = utc_now()
        self._active_leases.pop(lease.resource_id, None)
        lock = self._locks.get(lease.resource_id)
        if lock is not None and lock.locked():
            lock.release()

    def active_leases(self) -> List[Dict[str, Any]]:
        return [l.to_dict() for l in self._active_leases.values()]

    def all_leases(self) -> List[Dict[str, Any]]:
        return [l.to_dict() for l in self.lease_history]


@dataclass(frozen=True)
class CustodyTransferEvent:
    """Immutable audit record of a physical sample creation, split, transfer, or archive."""

    event_id: str
    sample_id: str
    parent_sample_id: Optional[str]
    event_type: str  # CREATED, SPLIT, TRANSFERRED, ANALYZED, ARCHIVED
    from_location: str
    to_location: str
    custodian_id: str
    mass_mg: float
    timestamp: datetime = field(default_factory=utc_now)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "sample_id": self.sample_id,
            "parent_sample_id": self.parent_sample_id,
            "event_type": self.event_type,
            "from_location": self.from_location,
            "to_location": self.to_location,
            "custodian_id": self.custodian_id,
            "mass_mg": self.mass_mg,
            "timestamp": self.timestamp.isoformat(),
            "metadata": dict(self.metadata),
        }


class SampleChainOfCustodyLedger:
    """Tracks end-to-end physical sample and aliquot lineage across instruments and robots."""

    def __init__(self) -> None:
        self.events: List[CustodyTransferEvent] = []
        self.children_by_parent: Dict[str, List[str]] = {}

    def record_creation(
        self,
        sample_id: str,
        location: str,
        custodian_id: str,
        mass_mg: float,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> CustodyTransferEvent:
        ev = CustodyTransferEvent(
            event_id=str(uuid.uuid4()),
            sample_id=sample_id,
            parent_sample_id=None,
            event_type="CREATED",
            from_location="PRECURSOR_MANIFOLD",
            to_location=location,
            custodian_id=custodian_id,
            mass_mg=mass_mg,
            metadata=dict(metadata or {}),
        )
        self.events.append(ev)
        return ev

    def record_split(
        self,
        parent_sample_id: str,
        child_sample_id: str,
        from_location: str,
        to_location: str,
        custodian_id: str,
        mass_mg: float,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> CustodyTransferEvent:
        self.children_by_parent.setdefault(parent_sample_id, []).append(child_sample_id)
        ev = CustodyTransferEvent(
            event_id=str(uuid.uuid4()),
            sample_id=child_sample_id,
            parent_sample_id=parent_sample_id,
            event_type="SPLIT",
            from_location=from_location,
            to_location=to_location,
            custodian_id=custodian_id,
            mass_mg=mass_mg,
            metadata=dict(metadata or {}),
        )
        self.events.append(ev)
        return ev

    def record_transfer(
        self,
        sample_id: str,
        from_location: str,
        to_location: str,
        custodian_id: str,
        mass_mg: float,
        event_type: str = "TRANSFERRED",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> CustodyTransferEvent:
        ev = CustodyTransferEvent(
            event_id=str(uuid.uuid4()),
            sample_id=sample_id,
            parent_sample_id=None,
            event_type=event_type,
            from_location=from_location,
            to_location=to_location,
            custodian_id=custodian_id,
            mass_mg=mass_mg,
            metadata=dict(metadata or {}),
        )
        self.events.append(ev)
        return ev

    def get_sample_history(self, sample_id: str) -> List[Dict[str, Any]]:
        """Return chronological custody events for a sample (including its parent batch if split)."""
        parent_ids = {
            e.parent_sample_id
            for e in self.events
            if e.sample_id == sample_id and e.parent_sample_id is not None
        }
        relevant = [
            e.to_dict()
            for e in self.events
            if e.sample_id == sample_id or e.sample_id in parent_ids
        ]
        return relevant
