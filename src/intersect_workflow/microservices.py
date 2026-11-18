"""INTERSECT Microservices & Event-Driven Architecture (Sprint 2).

Implements the ORNL INTERSECT Microservices / System-of-Systems architectural pattern:
- IntersectMessage: Standardized message envelope (command, reply, telemetry, event)
  with correlation IDs, capability routing keys, and provenance headers.
- IntersectEventBus: Asynchronous pub/sub and request/reply message broker supporting
  wildcard topic subscriptions (e.g., 'intersect.acl.*.telemetry').
- CapabilityServiceAdapter: Wraps any Actuator, Sensor, Instrument, or Robot as an
  autonomous microservice capability endpoint listening on command topics and publishing
  state/telemetry events to the broker.
- DistributedHardwareProxy: Drop-in HardwareRegistry adapter that routes PlanActions
  over the IntersectEventBus rather than direct in-memory calls.
"""

from __future__ import annotations

import asyncio
import fnmatch
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .hardware import Actuator, HardwareRegistry, Instrument, Robot, Sensor
from .models import ExecutionPhase, PlanAction, TargetComponentType, TelemetryPoint, utc_now


class MessageKind(str, Enum):
    """INTERSECT message classification."""

    COMMAND_REQUEST = "COMMAND_REQUEST"
    COMMAND_REPLY = "COMMAND_REPLY"
    TELEMETRY_EVENT = "TELEMETRY_EVENT"
    LIFECYCLE_EVENT = "LIFECYCLE_EVENT"
    SAFETY_ALERT = "SAFETY_ALERT"


@dataclass(frozen=True)
class IntersectMessage:
    """Standardized INTERSECT microservice message envelope."""

    topic: str
    kind: MessageKind
    sender_id: str
    payload: Dict[str, Any]
    message_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    correlation_id: Optional[str] = None
    reply_to: Optional[str] = None
    timestamp: datetime = field(default_factory=utc_now)
    headers: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize envelope to a JSON-compatible dictionary."""
        return {
            "message_id": self.message_id,
            "correlation_id": self.correlation_id,
            "topic": self.topic,
            "kind": self.kind.value,
            "sender_id": self.sender_id,
            "reply_to": self.reply_to,
            "timestamp": self.timestamp.isoformat(),
            "headers": dict(self.headers),
            "payload": self.payload,
        }


MessageHandler = Callable[[IntersectMessage], Awaitable[None]]


class IntersectEventBus:
    """In-memory async message broker supporting pub/sub wildcards and RPC request/reply."""

    def __init__(self, namespace: str = "intersect.acl") -> None:
        self.namespace = namespace
        self._subscriptions: List[tuple[str, MessageHandler]] = []
        self._pending_replies: Dict[str, asyncio.Future[IntersectMessage]] = {}
        self.message_log: List[IntersectMessage] = []

    def subscribe(self, topic_pattern: str, handler: MessageHandler) -> Callable[[], None]:
        """Subscribe a coroutine handler to a topic or glob pattern (e.g. 'intersect.acl.*.telemetry')."""
        entry = (topic_pattern, handler)
        self._subscriptions.append(entry)

        def _unsubscribe() -> None:
            if entry in self._subscriptions:
                self._subscriptions.remove(entry)

        return _unsubscribe

    async def publish(self, message: IntersectMessage) -> None:
        """Publish a message to all matching subscribers and resolve any awaiting RPC futures."""
        self.message_log.append(message)

        if (
            message.correlation_id
            and message.correlation_id in self._pending_replies
            and message.kind == MessageKind.COMMAND_REPLY
        ):
            fut = self._pending_replies.get(message.correlation_id)
            if fut and not fut.done():
                fut.set_result(message)

        matching_handlers = [
            handler
            for pattern, handler in list(self._subscriptions)
            if fnmatch.fnmatch(message.topic, pattern)
        ]
        if matching_handlers:
            await asyncio.gather(*(h(message) for h in matching_handlers))

    async def request(
        self,
        topic: str,
        sender_id: str,
        payload: Dict[str, Any],
        timeout_s: float = 5.0,
        headers: Optional[Dict[str, str]] = None,
    ) -> IntersectMessage:
        """Send a COMMAND_REQUEST message and await its correlated COMMAND_REPLY."""
        correlation_id = str(uuid.uuid4())
        reply_topic = f"{self.namespace}.replies.{sender_id}.{correlation_id}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[IntersectMessage] = loop.create_future()
        self._pending_replies[correlation_id] = future

        req_msg = IntersectMessage(
            topic=topic,
            kind=MessageKind.COMMAND_REQUEST,
            sender_id=sender_id,
            payload=payload,
            correlation_id=correlation_id,
            reply_to=reply_topic,
            headers=dict(headers or {}),
        )
        try:
            await self.publish(req_msg)
            return await asyncio.wait_for(future, timeout=timeout_s)
        finally:
            self._pending_replies.pop(correlation_id, None)


class CapabilityServiceAdapter:
    """Exposes a hardware subsystem as an INTERSECT microservice on the EventBus."""

    def __init__(
        self,
        bus: IntersectEventBus,
        component_type: TargetComponentType,
        component_id: str,
        component: Any,
    ) -> None:
        self.bus = bus
        self.component_type = component_type
        self.component_id = component_id
        self.component = component
        self.command_topic = (
            f"{bus.namespace}.capability.{component_type.value.lower()}.{component_id}.command"
        )
        self.telemetry_topic = (
            f"{bus.namespace}.capability.{component_type.value.lower()}.{component_id}.telemetry"
        )
        self._unsubscribe: Optional[Callable[[], None]] = None

    def start(self) -> None:
        """Register command listener on the IntersectEventBus."""
        if self._unsubscribe is None:
            self._unsubscribe = self.bus.subscribe(self.command_topic, self._handle_command)

    def stop(self) -> None:
        """Unregister command listener from the IntersectEventBus."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    async def _handle_command(self, message: IntersectMessage) -> None:
        if message.kind != MessageKind.COMMAND_REQUEST:
            return

        operation = str(message.payload.get("operation", "default"))
        parameters = dict(message.payload.get("parameters", {}))
        phase_str = str(message.payload.get("phase", ExecutionPhase.DURING_EXPERIMENT.value))
        phase = ExecutionPhase(phase_str)

        if self.component_type == TargetComponentType.ACTUATOR:
            actuator: Actuator = self.component
            result = await actuator.actuate(operation, parameters, phase=phase)
        elif self.component_type == TargetComponentType.SENSOR:
            sensor: Sensor = self.component
            pt = await sensor.measure(phase=phase, metadata={"operation": operation})
            result = {
                "sensor_id": pt.source_id,
                "metric": pt.metric,
                "value": pt.value,
                "unit": pt.unit,
                "telemetry": [pt],
            }
        elif self.component_type == TargetComponentType.INSTRUMENT:
            instrument: Instrument = self.component
            result = await instrument.execute_operation(operation, parameters, phase=phase)
        elif self.component_type == TargetComponentType.ROBOT:
            robot: Robot = self.component
            result = await robot.execute_action(operation, parameters, phase=phase)
        else:
            result = {"status": "acknowledged", "operation": operation, "parameters": parameters}

        # Publish any generated TelemetryPoints to the capability's telemetry topic
        telemetry_points: List[TelemetryPoint] = result.get("telemetry", [])
        for pt in telemetry_points:
            tel_msg = IntersectMessage(
                topic=self.telemetry_topic,
                kind=MessageKind.TELEMETRY_EVENT,
                sender_id=self.component_id,
                correlation_id=message.correlation_id,
                payload={
                    "source_id": pt.source_id,
                    "metric": pt.metric,
                    "value": pt.value,
                    "unit": pt.unit,
                    "phase": pt.phase.value,
                    "metadata": pt.metadata,
                },
            )
            await self.bus.publish(tel_msg)

        if message.reply_to:
            reply_msg = IntersectMessage(
                topic=message.reply_to,
                kind=MessageKind.COMMAND_REPLY,
                sender_id=self.component_id,
                correlation_id=message.correlation_id,
                payload={"result": result},
            )
            await self.bus.publish(reply_msg)


class DistributedHardwareRegistry(HardwareRegistry):
    """HardwareRegistry that dispatches all PlanActions as INTERSECT microservice RPCs."""

    def __init__(
        self,
        bus: IntersectEventBus,
        underlying_registry: Optional[HardwareRegistry] = None,
        timeout_s: float = 5.0,
    ) -> None:
        super().__init__()
        self.bus = bus
        self.timeout_s = timeout_s
        self.adapters: Dict[str, CapabilityServiceAdapter] = {}

        if underlying_registry is not None:
            for act in underlying_registry.actuators.values():
                self.register_actuator(act)
            for sens in underlying_registry.sensors.values():
                self.register_sensor(sens)
            for inst in underlying_registry.instruments.values():
                self.register_instrument(inst)
            for rob in underlying_registry.robots.values():
                self.register_robot(rob)

    def _ensure_adapter(
        self,
        component_type: TargetComponentType,
        component_id: str,
        component: Any,
    ) -> None:
        key = f"{component_type.value}:{component_id}"
        if key not in self.adapters:
            adapter = CapabilityServiceAdapter(
                bus=self.bus,
                component_type=component_type,
                component_id=component_id,
                component=component,
            )
            adapter.start()
            self.adapters[key] = adapter

    def register_actuator(self, actuator: Actuator) -> None:
        super().register_actuator(actuator)
        self._ensure_adapter(TargetComponentType.ACTUATOR, actuator.actuator_id, actuator)

    def register_sensor(self, sensor: Sensor) -> None:
        super().register_sensor(sensor)
        self._ensure_adapter(TargetComponentType.SENSOR, sensor.sensor_id, sensor)

    def register_instrument(self, instrument: Instrument) -> None:
        super().register_instrument(instrument)
        self._ensure_adapter(
            TargetComponentType.INSTRUMENT, instrument.instrument_id, instrument
        )
        for sensor in instrument.sensors.values():
            self._ensure_adapter(TargetComponentType.SENSOR, sensor.sensor_id, sensor)
        for actuator in instrument.actuators.values():
            self._ensure_adapter(TargetComponentType.ACTUATOR, actuator.actuator_id, actuator)

    def register_robot(self, robot: Robot) -> None:
        super().register_robot(robot)
        self._ensure_adapter(TargetComponentType.ROBOT, robot.robot_id, robot)
        for actuator in robot.actuators.values():
            self._ensure_adapter(TargetComponentType.ACTUATOR, actuator.actuator_id, actuator)
        for sensor in robot.sensors.values():
            self._ensure_adapter(TargetComponentType.SENSOR, sensor.sensor_id, sensor)

    async def dispatch_action(self, action: PlanAction) -> Dict[str, Any]:
        """Dispatch PlanAction over the IntersectEventBus via capability command/reply topics."""
        if action.target_type == TargetComponentType.CONTROLLER:
            return await super().dispatch_action(action)

        # Validate target existence so errors remain clear
        if action.target_type == TargetComponentType.ACTUATOR and action.target_id not in self.actuators:
            raise KeyError(f"Unknown Actuator '{action.target_id}'")
        if action.target_type == TargetComponentType.SENSOR and action.target_id not in self.sensors:
            raise KeyError(f"Unknown Sensor '{action.target_id}'")
        if action.target_type == TargetComponentType.INSTRUMENT and action.target_id not in self.instruments:
            raise KeyError(f"Unknown Instrument '{action.target_id}'")
        if action.target_type == TargetComponentType.ROBOT and action.target_id not in self.robots:
            raise KeyError(f"Unknown Robot '{action.target_id}'")

        topic = (
            f"{self.bus.namespace}.capability."
            f"{action.target_type.value.lower()}.{action.target_id}.command"
        )
        reply = await self.bus.request(
            topic=topic,
            sender_id="workflow_orchestrator",
            payload={
                "action_id": action.action_id,
                "operation": action.operation,
                "parameters": dict(action.parameters),
                "phase": action.phase.value,
            },
            timeout_s=self.timeout_s,
            headers={"action_name": action.name},
        )
        return dict(reply.payload.get("result", {}))
