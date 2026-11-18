"""Hardware and subsystem abstractions for INTERSECT Multi-Experiment Workflows.

Implements the four Context entities defined in the INTERSECT specification:
- Actuators: move or control something before, during and/or after running the experiment.
- Sensors: measure something before, during and/or after running the experiment.
- Instruments: contain sensors and potentially actuators.
- Robots: contain actuators and potentially sensors and execute predetermined actions
  from the experiment plan in an automated or autonomous fashion.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .models import ExecutionPhase, PlanAction, TargetComponentType, TelemetryPoint


class Actuator:
    """Allows moving or controlling something before, during, and/or after an experiment."""

    def __init__(
        self,
        actuator_id: str,
        name: str,
        initial_state: Optional[Dict[str, Any]] = None,
        handler: Optional[Callable[[str, Dict[str, Any], Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> None:
        self.actuator_id = actuator_id
        self.name = name
        self.state: Dict[str, Any] = dict(initial_state or {"active": False, "setpoint": 0.0})
        self._handler = handler

    async def actuate(
        self,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase = ExecutionPhase.DURING_EXPERIMENT,
    ) -> Dict[str, Any]:
        """Execute an actuator command and update internal state."""
        if self._handler is not None:
            result = self._handler(operation, parameters, self.state)
            self.state.update(result.get("state_updates", {}))
            return result

        if operation == "emergency_stop":
            self.state["active"] = False
            self.state["setpoint"] = 0.0
            self.state["emergency_stopped"] = True
            return {"status": "stopped", "state": dict(self.state), "phase": phase.value}

        self.state["active"] = True
        self.state.update(parameters)
        return {
            "actuator_id": self.actuator_id,
            "operation": operation,
            "applied_parameters": dict(parameters),
            "state": dict(self.state),
            "phase": phase.value,
        }


class Sensor:
    """Allows measuring something before, during, and/or after an experiment."""

    def __init__(
        self,
        sensor_id: str,
        name: str,
        metric: str,
        unit: str,
        read_fn: Optional[Callable[[Dict[str, Any]], float]] = None,
        default_value: float = 0.0,
    ) -> None:
        self.sensor_id = sensor_id
        self.name = name
        self.metric = metric
        self.unit = unit
        self._read_fn = read_fn
        self._value = default_value
        self.context: Dict[str, Any] = {}
        self.history: List[TelemetryPoint] = []

    def set_simulated_value(self, value: float) -> None:
        """Override current sensor reading for deterministic testing or simulation."""
        self._value = value

    def update_context(self, updates: Dict[str, Any]) -> None:
        """Update physical simulation context affecting sensor measurements."""
        self.context.update(updates)

    async def measure(
        self,
        phase: ExecutionPhase = ExecutionPhase.DURING_EXPERIMENT,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TelemetryPoint:
        """Sample the sensor and record a TelemetryPoint."""
        if self._read_fn is not None:
            value = float(self._read_fn(self.context))
        else:
            value = float(self._value)

        point = TelemetryPoint(
            source_id=self.sensor_id,
            metric=self.metric,
            value=value,
            unit=self.unit,
            phase=phase,
            metadata=dict(metadata or {}),
        )
        self.history.append(point)
        return point


class Instrument:
    """Contains sensors and potentially actuators to perform scientific measurements/operations."""

    def __init__(
        self,
        instrument_id: str,
        name: str,
        sensors: Optional[Dict[str, Sensor]] = None,
        actuators: Optional[Dict[str, Actuator]] = None,
        operation_handler: Optional[
            Callable[["Instrument", str, Dict[str, Any], ExecutionPhase], Dict[str, Any]]
        ] = None,
    ) -> None:
        if not sensors:
            raise ValueError(
                f"Instrument '{instrument_id}' must contain at least one Sensor per INTERSECT spec."
            )
        self.instrument_id = instrument_id
        self.name = name
        self.sensors: Dict[str, Sensor] = dict(sensors)
        self.actuators: Dict[str, Actuator] = dict(actuators or {})
        self._operation_handler = operation_handler

    async def execute_operation(
        self,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase = ExecutionPhase.DURING_EXPERIMENT,
    ) -> Dict[str, Any]:
        """Execute an instrument-level operation involving its actuators and sensors."""
        if self._operation_handler is not None:
            return self._operation_handler(self, operation, parameters, phase)

        actuator_outputs: Dict[str, Any] = {}
        for act_id, actuator in self.actuators.items():
            actuator_outputs[act_id] = await actuator.actuate(operation, parameters, phase=phase)

        readings: Dict[str, float] = {}
        telemetry_points: List[TelemetryPoint] = []
        for sens_id, sensor in self.sensors.items():
            sensor.update_context(parameters)
            pt = await sensor.measure(phase=phase, metadata={"operation": operation})
            readings[sens_id] = pt.value
            telemetry_points.append(pt)

        return {
            "instrument_id": self.instrument_id,
            "operation": operation,
            "actuator_outputs": actuator_outputs,
            "readings": readings,
            "telemetry": telemetry_points,
        }


class Robot:
    """Contains actuators and potentially sensors; executes predetermined actions autonomously."""

    def __init__(
        self,
        robot_id: str,
        name: str,
        actuators: Optional[Dict[str, Actuator]] = None,
        sensors: Optional[Dict[str, Sensor]] = None,
        autonomous_mode: bool = True,
        task_handler: Optional[
            Callable[["Robot", str, Dict[str, Any], ExecutionPhase], Dict[str, Any]]
        ] = None,
    ) -> None:
        if not actuators:
            raise ValueError(
                f"Robot '{robot_id}' must contain at least one Actuator per INTERSECT spec."
            )
        self.robot_id = robot_id
        self.name = name
        self.actuators: Dict[str, Actuator] = dict(actuators)
        self.sensors: Dict[str, Sensor] = dict(sensors or {})
        self.autonomous_mode = autonomous_mode
        self._task_handler = task_handler

    async def execute_action(
        self,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase = ExecutionPhase.DURING_EXPERIMENT,
    ) -> Dict[str, Any]:
        """Execute a predetermined robotic manipulation/transfer task."""
        if self._task_handler is not None:
            return self._task_handler(self, operation, parameters, phase)

        pre_checks: Dict[str, float] = {}
        telemetry_points: List[TelemetryPoint] = []
        for sens_id, sensor in self.sensors.items():
            pt = await sensor.measure(phase=phase, metadata={"robot_op": operation})
            pre_checks[sens_id] = pt.value
            telemetry_points.append(pt)

        actuator_results: Dict[str, Any] = {}
        for act_id, actuator in self.actuators.items():
            actuator_results[act_id] = await actuator.actuate(operation, parameters, phase=phase)

        return {
            "robot_id": self.robot_id,
            "autonomous": self.autonomous_mode,
            "operation": operation,
            "sensor_checks": pre_checks,
            "actuator_results": actuator_results,
            "telemetry": telemetry_points,
        }


@dataclass
class HardwareRegistry:
    """Centralized registry of Actuators, Sensors, Instruments, and Robots."""

    actuators: Dict[str, Actuator] = field(default_factory=dict)
    sensors: Dict[str, Sensor] = field(default_factory=dict)
    instruments: Dict[str, Instrument] = field(default_factory=dict)
    robots: Dict[str, Robot] = field(default_factory=dict)

    def register_actuator(self, actuator: Actuator) -> None:
        self.actuators[actuator.actuator_id] = actuator

    def register_sensor(self, sensor: Sensor) -> None:
        self.sensors[sensor.sensor_id] = sensor

    def register_instrument(self, instrument: Instrument) -> None:
        self.instruments[instrument.instrument_id] = instrument
        for sensor in instrument.sensors.values():
            self.sensors.setdefault(sensor.sensor_id, sensor)
        for actuator in instrument.actuators.values():
            self.actuators.setdefault(actuator.actuator_id, actuator)

    def register_robot(self, robot: Robot) -> None:
        self.robots[robot.robot_id] = robot
        for actuator in robot.actuators.values():
            self.actuators.setdefault(actuator.actuator_id, actuator)
        for sensor in robot.sensors.values():
            self.sensors.setdefault(sensor.sensor_id, sensor)

    async def dispatch_action(self, action: PlanAction) -> Dict[str, Any]:
        """Dispatch a PlanAction to its target subsystem."""
        if action.target_type == TargetComponentType.ACTUATOR:
            if action.target_id not in self.actuators:
                raise KeyError(f"Unknown Actuator '{action.target_id}'")
            return await self.actuators[action.target_id].actuate(
                action.operation, action.parameters, phase=action.phase
            )

        if action.target_type == TargetComponentType.SENSOR:
            if action.target_id not in self.sensors:
                raise KeyError(f"Unknown Sensor '{action.target_id}'")
            pt = await self.sensors[action.target_id].measure(
                phase=action.phase, metadata={"action_id": action.action_id}
            )
            return {
                "sensor_id": pt.source_id,
                "metric": pt.metric,
                "value": pt.value,
                "unit": pt.unit,
                "telemetry": [pt],
            }

        if action.target_type == TargetComponentType.INSTRUMENT:
            if action.target_id not in self.instruments:
                raise KeyError(f"Unknown Instrument '{action.target_id}'")
            return await self.instruments[action.target_id].execute_operation(
                action.operation, action.parameters, phase=action.phase
            )

        if action.target_type == TargetComponentType.ROBOT:
            if action.target_id not in self.robots:
                raise KeyError(f"Unknown Robot '{action.target_id}'")
            return await self.robots[action.target_id].execute_action(
                action.operation, action.parameters, phase=action.phase
            )

        if action.target_type == TargetComponentType.CONTROLLER:
            return {
                "controller_id": action.target_id,
                "operation": action.operation,
                "parameters": dict(action.parameters),
                "status": "acknowledged",
            }

        raise ValueError(f"Unsupported TargetComponentType: {action.target_type}")
