"""National Lab & Industrial Hardware Protocol Bridges (EPICS, OPC-UA & SiLA2) (Sprint 6).

Implements wire-level protocol translators for INTERSECT hardware capabilities:
- EPICSChannelAccessBridge: Maps beamline/XRM actions & telemetry to EPICS Process
  Variables (PVs) using caput, caget, and camonitor frames.
- OPCUAIndustrialBridge: Maps reactor/process actuators & sensors to OPC-UA NodeIds
  (WriteValue / DataChangeNotification frames).
- SiLA2LaboratoryBridge: Maps analytical & robotic instruments (GC, HPLC, Sample Robot)
  to SiLA 2 Feature Command & ObservableProperty frames.
- ProtocolBridgedHardwareRegistry: Transparently translates and logs wire frames for
  every dispatched PlanAction and emitted TelemetryPoint.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List

from .hardware import HardwareRegistry
from .models import PlanAction, TargetComponentType, TelemetryPoint, utc_now


class HardwareProtocol(str, Enum):
    """Supported national-lab and industrial hardware wire protocols."""

    EPICS_CA = "EPICS_CA"
    OPC_UA = "OPC_UA"
    SILA_2 = "SILA_2"


@dataclass(frozen=True)
class ProtocolWireFrame:
    """Captured wire-level protocol frame for an action command or sensor readback."""

    protocol: HardwareProtocol
    direction: str  # "COMMAND_WRITE" or "TELEMETRY_READBACK"
    address: str  # EPICS PV name, OPC-UA NodeId, or SiLA2 fully-qualified identifier
    operation: str  # e.g., "caput", "camonitor", "WriteValue", "SiLA2Command"
    payload: Dict[str, Any]
    timestamp: datetime = field(default_factory=utc_now)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "protocol": self.protocol.value,
            "direction": self.direction,
            "address": self.address,
            "operation": self.operation,
            "payload": dict(self.payload),
            "timestamp": self.timestamp.isoformat(),
        }


class EPICSChannelAccessBridge:
    """Translates beamline/X-ray microscopy operations to EPICS Process Variables (PVs)."""

    def __init__(self, prefix: str = "ORNL:SNS:XRM") -> None:
        self.prefix = prefix

    def translate_command(self, action: PlanAction) -> List[ProtocolWireFrame]:
        target_upper = action.target_id.upper()
        op_upper = action.operation.upper()
        frames: List[ProtocolWireFrame] = []
        if not action.parameters:
            frames.append(
                ProtocolWireFrame(
                    protocol=HardwareProtocol.EPICS_CA,
                    direction="COMMAND_WRITE",
                    address=f"{self.prefix}:{target_upper}:{op_upper}:PROC",
                    operation="caput",
                    payload={"value": 1, "action_id": action.action_id},
                )
            )
        else:
            for k, v in action.parameters.items():
                pv_name = f"{self.prefix}:{target_upper}:{k.upper()}_SP"
                frames.append(
                    ProtocolWireFrame(
                        protocol=HardwareProtocol.EPICS_CA,
                        direction="COMMAND_WRITE",
                        address=pv_name,
                        operation="caput",
                        payload={"value": v, "action_id": action.action_id},
                    )
                )
        return frames

    def translate_telemetry(self, pt: TelemetryPoint) -> ProtocolWireFrame:
        src_upper = pt.source_id.upper()
        metric_upper = pt.metric.upper()
        return ProtocolWireFrame(
            protocol=HardwareProtocol.EPICS_CA,
            direction="TELEMETRY_READBACK",
            address=f"{self.prefix}:{src_upper}:{metric_upper}_RBV",
            operation="camonitor",
            payload={"value": pt.value, "egu": pt.unit, "phase": pt.phase.value},
        )


class OPCUAIndustrialBridge:
    """Translates chemical reactor and actuator operations to OPC-UA NodeIds."""

    def __init__(self, namespace_index: int = 2, root_node: str = "ACL.Process") -> None:
        self.ns = namespace_index
        self.root_node = root_node

    def translate_command(self, action: PlanAction) -> List[ProtocolWireFrame]:
        node_id = f"ns={self.ns};s={self.root_node}.{action.target_id}.{action.operation}"
        return [
            ProtocolWireFrame(
                protocol=HardwareProtocol.OPC_UA,
                direction="COMMAND_WRITE",
                address=node_id,
                operation="WriteValue",
                payload={"parameters": dict(action.parameters), "action_id": action.action_id},
            )
        ]

    def translate_telemetry(self, pt: TelemetryPoint) -> ProtocolWireFrame:
        node_id = f"ns={self.ns};s={self.root_node}.{pt.source_id}.{pt.metric}"
        return ProtocolWireFrame(
            protocol=HardwareProtocol.OPC_UA,
            direction="TELEMETRY_READBACK",
            address=node_id,
            operation="DataChangeNotification",
            payload={"value": pt.value, "unit": pt.unit, "status_code": "Good"},
        )


class SiLA2LaboratoryBridge:
    """Translates analytical instruments (GC, HPLC) and sample robots to SiLA 2 features."""

    def __init__(self, org_domain: str = "gov.ornl.intersect.acl") -> None:
        self.org_domain = org_domain

    def translate_command(self, action: PlanAction) -> List[ProtocolWireFrame]:
        fqi = (
            f"{self.org_domain}/instruments/{action.target_id}/v1/"
            f"Command/{action.operation}"
        )
        return [
            ProtocolWireFrame(
                protocol=HardwareProtocol.SILA_2,
                direction="COMMAND_WRITE",
                address=fqi,
                operation="SiLA2ObservableCommand",
                payload={"parameters": dict(action.parameters), "action_id": action.action_id},
            )
        ]

    def translate_telemetry(self, pt: TelemetryPoint) -> ProtocolWireFrame:
        fqi = (
            f"{self.org_domain}/sensors/{pt.source_id}/v1/"
            f"Property/{pt.metric}"
        )
        return ProtocolWireFrame(
            protocol=HardwareProtocol.SILA_2,
            direction="TELEMETRY_READBACK",
            address=fqi,
            operation="SiLA2ObservableProperty",
            payload={"value": pt.value, "unit": pt.unit},
        )


class ProtocolBridgedHardwareRegistry(HardwareRegistry):
    """Routes PlanActions & TelemetryPoints through EPICS, OPC-UA, and SiLA 2 protocol bridges."""

    def __init__(self, underlying_registry: HardwareRegistry) -> None:
        super().__init__(
            actuators=dict(underlying_registry.actuators),
            sensors=dict(underlying_registry.sensors),
            instruments=dict(underlying_registry.instruments),
            robots=dict(underlying_registry.robots),
        )
        self.underlying = underlying_registry
        self.epics = EPICSChannelAccessBridge()
        self.opcua = OPCUAIndustrialBridge()
        self.sila2 = SiLA2LaboratoryBridge()
        self.wire_frames: List[ProtocolWireFrame] = []

    def _select_protocol(self, target_id: str, target_type: TargetComponentType) -> HardwareProtocol:
        tid = target_id.lower()
        if "xrm" in tid or "beamline" in tid:
            return HardwareProtocol.EPICS_CA
        if (
            target_type == TargetComponentType.ROBOT
            or "gc" in tid
            or "hplc" in tid
            or "vial" in tid
        ):
            return HardwareProtocol.SILA_2
        return HardwareProtocol.OPC_UA

    async def dispatch_action(self, action: PlanAction) -> Dict[str, Any]:
        proto = self._select_protocol(action.target_id, action.target_type)
        if proto == HardwareProtocol.EPICS_CA:
            self.wire_frames.extend(self.epics.translate_command(action))
        elif proto == HardwareProtocol.SILA_2:
            self.wire_frames.extend(self.sila2.translate_command(action))
        else:
            self.wire_frames.extend(self.opcua.translate_command(action))

        output = await self.underlying.dispatch_action(action)
        for pt in output.get("telemetry", []):
            pt_proto = self._select_protocol(pt.source_id, TargetComponentType.SENSOR)
            if pt_proto == HardwareProtocol.EPICS_CA:
                self.wire_frames.append(self.epics.translate_telemetry(pt))
            elif pt_proto == HardwareProtocol.SILA_2:
                self.wire_frames.append(self.sila2.translate_telemetry(pt))
            else:
                self.wire_frames.append(self.opcua.translate_telemetry(pt))

        return output

    def summary(self, limit: int = 100) -> Dict[str, Any]:
        counts: Dict[str, int] = {"EPICS_CA": 0, "OPC_UA": 0, "SILA_2": 0}
        for f in self.wire_frames:
            counts[f.protocol.value] = counts.get(f.protocol.value, 0) + 1
        return {
            "total_frames": len(self.wire_frames),
            "counts_by_protocol": counts,
            "frames": [f.to_dict() for f in self.wire_frames[-limit:]],
        }
