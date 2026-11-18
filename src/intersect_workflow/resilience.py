"""Fault Tolerance, Retry Policies, Circuit Breakers & Digital Twin Simulator (Sprint 3).

Implements:
- RetryPolicy: Transient fault recovery with exponential backoff and optional
  predetermined fallback/recalibration action before retry.
- InstrumentCircuitBreaker: Protects physical instruments/robots from cascading
  faults (CLOSED -> OPEN -> HALF_OPEN state machine).
- DeadLetterQueue: Captures failed messages/actions for inspection and replay.
- DigitalTwinSimulator: Injects controlled sensor drift, measurement noise, or
  transient hardware faults for testing and operational drills.
- ResilientHardwareRegistry: Wraps any HardwareRegistry with resource contention
  leases, circuit breakers, retry policies, chain-of-custody tracking, and DLQ capture.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from .federation import ResourceContentionScheduler, SampleChainOfCustodyLedger
from .hardware import HardwareRegistry
from .microservices import IntersectEventBus, IntersectMessage, MessageKind
from .models import ExecutionPhase, PlanAction, TargetComponentType, utc_now


class CircuitBreakerState(str, Enum):
    """States of an InstrumentCircuitBreaker."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreakerOpenError(RuntimeError):
    """Raised when an action targets a subsystem whose circuit breaker is OPEN."""


@dataclass
class RetryPolicy:
    """Retry policy with exponential backoff and optional fallback recovery action."""

    max_attempts: int = 3
    initial_backoff_s: float = 0.01
    backoff_multiplier: float = 2.0
    fallback_action: Optional[PlanAction] = None


class InstrumentCircuitBreaker:
    """Per-component circuit breaker preventing repeated calls to a faulted instrument."""

    def __init__(
        self,
        target_id: str,
        failure_threshold: int = 3,
        recovery_timeout_s: float = 1.0,
    ) -> None:
        self.target_id = target_id
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self.state = CircuitBreakerState.CLOSED
        self.failure_count = 0
        self.last_failure_monotonic: Optional[float] = None

    def before_call(self) -> None:
        if self.state == CircuitBreakerState.OPEN:
            now = time.monotonic()
            if (
                self.last_failure_monotonic is not None
                and (now - self.last_failure_monotonic) >= self.recovery_timeout_s
            ):
                self.state = CircuitBreakerState.HALF_OPEN
            else:
                raise CircuitBreakerOpenError(
                    f"Circuit breaker for '{self.target_id}' is OPEN "
                    f"(failures={self.failure_count})."
                )

    def record_success(self) -> None:
        self.failure_count = 0
        self.state = CircuitBreakerState.CLOSED

    def record_failure(self) -> None:
        self.failure_count += 1
        self.last_failure_monotonic = time.monotonic()
        if self.failure_count >= self.failure_threshold:
            self.state = CircuitBreakerState.OPEN

    def reset(self) -> None:
        self.failure_count = 0
        self.last_failure_monotonic = None
        self.state = CircuitBreakerState.CLOSED

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target_id": self.target_id,
            "state": self.state.value,
            "failure_count": self.failure_count,
            "failure_threshold": self.failure_threshold,
            "recovery_timeout_s": self.recovery_timeout_s,
        }


@dataclass
class DeadLetterEntry:
    """Record of an unrecoverable action or message stored in the DeadLetterQueue."""

    entry_id: str
    target_id: str
    action: PlanAction
    error_message: str
    attempts: int
    failed_at: datetime = field(default_factory=utc_now)
    replayed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "target_id": self.target_id,
            "action_id": self.action.action_id,
            "operation": self.action.operation,
            "parameters": dict(self.action.parameters),
            "error_message": self.error_message,
            "attempts": self.attempts,
            "failed_at": self.failed_at.isoformat(),
            "replayed": self.replayed,
        }


class DeadLetterQueue:
    """Captures failed hardware actions or broker messages and supports replay."""

    def __init__(self) -> None:
        self.entries: List[DeadLetterEntry] = []

    def push(self, action: PlanAction, error_message: str, attempts: int) -> DeadLetterEntry:
        entry = DeadLetterEntry(
            entry_id=str(uuid.uuid4()),
            target_id=action.target_id,
            action=action,
            error_message=error_message,
            attempts=attempts,
        )
        self.entries.append(entry)
        return entry

    def pending_entries(self) -> List[DeadLetterEntry]:
        return [e for e in self.entries if not e.replayed]

    async def replay_all(self, dispatch_fn: Callable[[PlanAction], Any]) -> List[Dict[str, Any]]:
        """Replay all pending Dead-Letter Queue actions through dispatch_fn."""
        results: List[Dict[str, Any]] = []
        for entry in self.pending_entries():
            out = await dispatch_fn(entry.action)
            entry.replayed = True
            results.append({"entry_id": entry.entry_id, "action_id": entry.action.action_id, "output": out})
        return results


class DigitalTwinSimulator:
    """Controls simulated physical anomalies, drift, and transient hardware faults."""

    def __init__(self, registry: HardwareRegistry) -> None:
        self.registry = registry
        self.transient_fault_counts: Dict[str, int] = {}
        self.sensor_offsets: Dict[str, float] = {}
        self.active_anomalies: List[Dict[str, Any]] = []

    def inject_transient_faults(self, target_id: str, fail_next_n_calls: int = 1) -> None:
        """Cause the next N dispatches to target_id to raise a transient RuntimeError."""
        self.transient_fault_counts[target_id] = max(0, int(fail_next_n_calls))
        self.active_anomalies.append(
            {
                "type": "transient_fault",
                "target_id": target_id,
                "fail_next_n_calls": fail_next_n_calls,
                "timestamp": utc_now().isoformat(),
            }
        )

    def inject_sensor_drift(self, sensor_id: str, delta: float) -> None:
        """Apply an additive drift offset or simulated value override to a sensor."""
        self.sensor_offsets[sensor_id] = float(delta)
        if sensor_id in self.registry.sensors:
            sensor = self.registry.sensors[sensor_id]
            if sensor_id == "reactor_pressure_sensor":
                sensor.update_context({"simulated_overpressure": max(1.0, 2.5 + delta)})
            else:
                sensor.set_simulated_value(sensor._value + delta)
        self.active_anomalies.append(
            {
                "type": "sensor_drift",
                "sensor_id": sensor_id,
                "delta": delta,
                "timestamp": utc_now().isoformat(),
            }
        )

    def reset_all(self) -> None:
        """Clear all injected faults and restore normal sensor baselines."""
        self.transient_fault_counts.clear()
        self.sensor_offsets.clear()
        self.active_anomalies.clear()
        if "reactor_pressure_sensor" in self.registry.sensors:
            self.registry.sensors["reactor_pressure_sensor"].context.pop(
                "simulated_overpressure", None
            )
        if "hplc_column_pressure_sensor" in self.registry.sensors:
            self.registry.sensors["hplc_column_pressure_sensor"].set_simulated_value(185.0)

    def consume_fault_if_present(self, target_id: str) -> bool:
        """Decrement and return True if a simulated transient fault should fire now."""
        remaining = self.transient_fault_counts.get(target_id, 0)
        if remaining > 0:
            self.transient_fault_counts[target_id] = remaining - 1
            return True
        return False


class ResilientHardwareRegistry(HardwareRegistry):
    """Wraps a HardwareRegistry with mutex leasing, retries, circuit breakers, and custody logging."""

    def __init__(
        self,
        underlying_registry: HardwareRegistry,
        scheduler: Optional[ResourceContentionScheduler] = None,
        custody_ledger: Optional[SampleChainOfCustodyLedger] = None,
        dlq: Optional[DeadLetterQueue] = None,
        digital_twin: Optional[DigitalTwinSimulator] = None,
        default_retry_policy: Optional[RetryPolicy] = None,
        failure_threshold: int = 3,
        recovery_timeout_s: float = 0.5,
    ) -> None:
        super().__init__(
            actuators=dict(underlying_registry.actuators),
            sensors=dict(underlying_registry.sensors),
            instruments=dict(underlying_registry.instruments),
            robots=dict(underlying_registry.robots),
        )
        self.underlying = underlying_registry
        self.scheduler = scheduler or ResourceContentionScheduler()
        self.custody_ledger = custody_ledger or SampleChainOfCustodyLedger()
        self.dlq = dlq or DeadLetterQueue()
        self.digital_twin = digital_twin or DigitalTwinSimulator(underlying_registry)
        self.default_retry_policy = default_retry_policy or RetryPolicy(
            max_attempts=3, initial_backoff_s=0.005, backoff_multiplier=2.0
        )
        self.retry_policies_by_target: Dict[str, RetryPolicy] = {}
        self.circuit_breakers: Dict[str, InstrumentCircuitBreaker] = {}
        self._failure_threshold = failure_threshold
        self._recovery_timeout_s = recovery_timeout_s
        self.total_retries_executed: int = 0

    def set_retry_policy(self, target_id: str, policy: RetryPolicy) -> None:
        self.retry_policies_by_target[target_id] = policy

    def get_circuit_breaker(self, target_id: str) -> InstrumentCircuitBreaker:
        if target_id not in self.circuit_breakers:
            self.circuit_breakers[target_id] = InstrumentCircuitBreaker(
                target_id=target_id,
                failure_threshold=self._failure_threshold,
                recovery_timeout_s=self._recovery_timeout_s,
            )
        return self.circuit_breakers[target_id]

    async def dispatch_action(self, action: PlanAction) -> Dict[str, Any]:
        """Acquire exclusive resource lease, enforce circuit breaker & retry policy, and record custody."""
        cb = self.get_circuit_breaker(action.target_id)
        try:
            cb.before_call()
        except CircuitBreakerOpenError as exc:
            self.dlq.push(action, str(exc), 0)
            raise

        policy = self.retry_policies_by_target.get(action.target_id, self.default_retry_policy)
        lease = await self.scheduler.acquire(
            resource_id=action.target_id,
            holder_id=action.action_id,
        )
        try:
            attempt = 0
            backoff = policy.initial_backoff_s
            last_exc: Optional[Exception] = None

            while attempt < max(1, policy.max_attempts):
                attempt += 1
                try:
                    cb.before_call()
                    if self.digital_twin.consume_fault_if_present(action.target_id):
                        raise RuntimeError(
                            f"Simulated transient hardware fault on '{action.target_id}' (attempt {attempt})"
                        )
                    output = await self.underlying.dispatch_action(action)
                    cb.record_success()
                    self._record_automatic_custody(action, output)
                    return output
                except CircuitBreakerOpenError:
                    self.dlq.push(action, f"CircuitBreaker OPEN on {action.target_id}", attempt)
                    raise
                except Exception as exc:
                    last_exc = exc
                    cb.record_failure()
                    if attempt >= policy.max_attempts or cb.state == CircuitBreakerState.OPEN:
                        break
                    self.total_retries_executed += 1
                    if policy.fallback_action is not None:
                        await self.underlying.dispatch_action(policy.fallback_action)
                    await asyncio.sleep(backoff)
                    backoff *= policy.backoff_multiplier

            assert last_exc is not None
            self.dlq.push(action, str(last_exc), attempt)
            raise last_exc
        finally:
            self.scheduler.release(lease)

    def _record_automatic_custody(self, action: PlanAction, output: Dict[str, Any]) -> None:
        """Automatically populate SampleChainOfCustodyLedger for ACL synthesis, splitting & analysis."""
        artifacts = output.get("artifacts", {})
        if "synthesized_batch_id" in artifacts:
            batch_id = str(artifacts["synthesized_batch_id"])
            mass = float(artifacts.get("synthesized_mass_mg", 150.0))
            self.custody_ledger.record_creation(
                sample_id=batch_id,
                location=action.target_id,
                custodian_id=action.action_id,
                mass_mg=mass,
                metadata={"conversion_yield_pct": artifacts.get("conversion_yield_pct")},
            )

        for key, dest_inst in (
            ("gc_aliquot", "gc_instrument"),
            ("hplc_aliquot", "hplc_instrument"),
            ("xrm_aliquot", "xrm_instrument"),
        ):
            if key in artifacts and isinstance(artifacts[key], dict):
                vial_id = str(artifacts[key].get("vial_id", key))
                mass = float(artifacts[key].get("mass_mg", 50.0))
                parent_id = str(action.parameters.get("batch_id", "ACL-BATCH-2026-01"))
                self.custody_ledger.record_split(
                    parent_sample_id=parent_id,
                    child_sample_id=vial_id,
                    from_location=action.target_id,
                    to_location=dest_inst,
                    custodian_id=action.target_id,
                    mass_mg=mass,
                    metadata={"aliquot_type": key},
                )

        if action.operation == "archive_vials":
            dest = str(action.parameters.get("destination", "ARCHIVE_VAULT"))
            for vial_id in ("VIAL-GC-01", "VIAL-HPLC-01", "VIAL-XRM-01"):
                self.custody_ledger.record_transfer(
                    sample_id=vial_id,
                    from_location="characterization_bay",
                    to_location=dest,
                    custodian_id=action.target_id,
                    mass_mg=50.0,
                    event_type="ARCHIVED",
                )
