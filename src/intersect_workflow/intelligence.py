"""Advanced Scientific Intelligence & Human-in-the-Loop Controls (Sprint 2).

Implements:
- ResponseSurfaceDoEOptimizer: Multi-parameter surrogate / response-surface optimizer
  using radial-basis / inverse-distance-weighted interpolation + exploration bonus
  (Upper Confidence Bound) over continuous parameter bounds to build a
  DesignOfExperimentsPolicy.
- ContinuousSafetyWatchdog: Background asyncio task that polls SafetyConditions at
  high frequency during experiment runs and triggers emergency response actions if
  a sensor threshold is violated mid-step.
- HumanInTheLoopGate: Manages operator approval requests, parameter overrides, and
  audit logging for actions with requires_human_confirmation=True.
"""

from __future__ import annotations

import asyncio
import math
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from .hardware import HardwareRegistry
from .models import (
    ActionExecutionRecord,
    DesignOfExperimentsPolicy,
    ExecutionPhase,
    ExecutionStatus,
    PlanAction,
    SafetyCondition,
    SafetyEventRecord,
    TelemetryPoint,
    utc_now,
)


@dataclass(frozen=True)
class ParameterBound:
    """Continuous search bound and resolution for a DoE parameter."""

    name: str
    lower: float
    upper: float
    step: float = 1.0

    def candidates(self) -> List[float]:
        """Generate discrete candidate grid points along [lower, upper]."""
        if self.step <= 0 or self.upper <= self.lower:
            return [self.lower]
        count = int(round((self.upper - self.lower) / self.step))
        pts = [round(self.lower + i * self.step, 6) for i in range(count + 1)]
        if pts[-1] < self.upper:
            pts.append(self.upper)
        return pts

    def normalize(self, value: float) -> float:
        if self.upper <= self.lower:
            return 0.0
        return (value - self.lower) / (self.upper - self.lower)


class ResponseSurfaceDoEOptimizer:
    """Surrogate response-surface + Upper Confidence Bound (UCB) DoE optimizer.

    Fits an inverse-distance-weighted Gaussian kernel surrogate over observed
    (parameters -> target_metric) evaluations and balances predicted performance
    (exploitation) with distance to nearest observed sample (exploration).
    """

    def __init__(
        self,
        bounds: List[ParameterBound],
        target_metric: str,
        target_threshold: float,
        maximize: bool = True,
        exploration_weight: float = 0.25,
        bandwidth: float = 0.35,
    ) -> None:
        if not bounds:
            raise ValueError("ResponseSurfaceDoEOptimizer requires at least one ParameterBound.")
        self.bounds = list(bounds)
        self.target_metric = target_metric
        self.target_threshold = target_threshold
        self.maximize = maximize
        self.exploration_weight = exploration_weight
        self.bandwidth = bandwidth

    def _extract_metric(self, entry: Dict[str, Any]) -> float:
        metrics = entry.get("metrics", {})
        if self.target_metric in metrics and isinstance(
            metrics[self.target_metric], (int, float)
        ):
            return float(metrics[self.target_metric])
        for v in metrics.values():
            if isinstance(v, dict) and self.target_metric in v:
                return float(v[self.target_metric])
        return 0.0

    def _extract_vector(self, params: Dict[str, Any]) -> List[float]:
        vec: List[float] = []
        for b in self.bounds:
            raw = float(params.get(b.name, b.lower))
            vec.append(b.normalize(raw))
        return vec

    @staticmethod
    def _euclidean(a: List[float], b: List[float]) -> float:
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))

    def propose_next(
        self,
        iteration: int,
        history: List[Dict[str, Any]],
        current_parameters: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Compute the next optimal parameter combination using the UCB surrogate."""
        # Build Cartesian candidate grid across parameter bounds
        grids: List[List[Tuple[str, float]]] = [
            [(b.name, v) for v in b.candidates()] for b in self.bounds
        ]
        candidates: List[Dict[str, float]] = [{}]
        for g in grids:
            next_cands: List[Dict[str, float]] = []
            for prefix in candidates:
                for k, v in g:
                    merged = dict(prefix)
                    merged[k] = v
                    next_cands.append(merged)
            candidates = next_cands

        observed_points: List[Tuple[List[float], float]] = []
        for h in history:
            p = h.get("parameters", {})
            # Support both experiment-level parameters and workflow-level nested dicts
            flat_p: Dict[str, Any] = {}
            for k, val in p.items():
                if isinstance(val, dict):
                    flat_p.update(val)
                else:
                    flat_p[k] = val
            vec = self._extract_vector(flat_p)
            y = self._extract_metric(h)
            sign_y = y if self.maximize else -y
            observed_points.append((vec, sign_y))

        if not observed_points:
            return {b.name: round((b.lower + b.upper) / 2.0, 4) for b in self.bounds}

        y_vals = [pt[1] for pt in observed_points]
        y_min, y_max = min(y_vals), max(y_vals)
        y_span = max(1e-6, y_max - y_min)

        best_candidate: Optional[Dict[str, float]] = None
        best_ucb = -float("inf")

        for cand in candidates:
            c_vec = self._extract_vector(cand)
            min_dist = min(self._euclidean(c_vec, obs_vec) for obs_vec, _ in observed_points)
            # Skip already evaluated exact points unless no other candidate exists
            if min_dist < 1e-6:
                continue

            # Gaussian kernel interpolation for predicted mean
            weights: List[float] = []
            norm_ys: List[float] = []
            for obs_vec, obs_y in observed_points:
                dist = self._euclidean(c_vec, obs_vec)
                w = math.exp(-((dist / max(1e-3, self.bandwidth)) ** 2))
                weights.append(w)
                norm_ys.append((obs_y - y_min) / y_span)

            w_sum = sum(weights)
            pred_mean = (
                sum(w * ny for w, ny in zip(weights, norm_ys)) / w_sum
                if w_sum > 1e-9
                else 0.5
            )
            # Uncertainty grows with distance to nearest evaluated sample
            uncertainty = min(1.0, min_dist / math.sqrt(len(self.bounds)))
            # Add gentle directional drift toward upper bound when all observations are flat
            directional_tiebreak = sum(c_vec) / len(c_vec) * 0.05
            ucb_score = pred_mean + self.exploration_weight * uncertainty + directional_tiebreak

            if ucb_score > best_ucb:
                best_ucb = ucb_score
                best_candidate = cand

        return dict(best_candidate or candidates[-1])

    def to_policy(
        self,
        policy_id: str,
        max_iterations: int = 5,
        description: str = "Response-Surface Surrogate UCB Optimization Policy",
    ) -> DesignOfExperimentsPolicy:
        """Create a DesignOfExperimentsPolicy backed by this optimizer."""

        def _satisfied(payload: Dict[str, Any]) -> bool:
            val = self._extract_metric(payload)
            return val >= self.target_threshold if self.maximize else val <= self.target_threshold

        return DesignOfExperimentsPolicy(
            policy_id=policy_id,
            description=description,
            max_iterations=max_iterations,
            objective_satisfied=_satisfied,
            propose_next_parameters=self.propose_next,
        )


class ContinuousSafetyWatchdog:
    """Background polling task that continuously monitors SafetyConditions during execution."""

    def __init__(
        self,
        registry: HardwareRegistry,
        experiment_id: str,
        safety_conditions: List[SafetyCondition],
        poll_interval_s: float = 0.02,
    ) -> None:
        self.registry = registry
        self.experiment_id = experiment_id
        self.safety_conditions = list(safety_conditions)
        self.poll_interval_s = poll_interval_s
        self.abort_event = asyncio.Event()
        self.telemetry: List[TelemetryPoint] = []
        self.safety_events: List[SafetyEventRecord] = []
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False

    def start(self) -> None:
        if not self._running and self.safety_conditions:
            self._running = True
            self._task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def check_once(self) -> bool:
        """Perform one immediate pass across all safety conditions; return True if aborted."""
        for safety in self.safety_conditions:
            if safety.sensor_id not in self.registry.sensors:
                continue
            sensor = self.registry.sensors[safety.sensor_id]
            pt = await sensor.measure(
                phase=ExecutionPhase.DURING_EXPERIMENT,
                metadata={"watchdog_safety_id": safety.safety_id},
            )
            self.telemetry.append(pt)
            if not safety.is_safe(pt.value):
                response_records: List[ActionExecutionRecord] = []
                for resp in safety.response_actions:
                    r_start = utc_now()
                    r_out = await self.registry.dispatch_action(resp)
                    r_end = utc_now()
                    response_records.append(
                        ActionExecutionRecord(
                            action_id=resp.action_id,
                            name=resp.name,
                            phase=resp.phase,
                            target_id=resp.target_id,
                            operation=resp.operation,
                            parameters_used=deepcopy(resp.parameters),
                            status=ExecutionStatus.COMPLETED,
                            output={k: v for k, v in r_out.items() if k != "telemetry"},
                            started_at=r_start,
                            completed_at=r_end,
                        )
                    )
                self.safety_events.append(
                    SafetyEventRecord(
                        safety_id=safety.safety_id,
                        experiment_id=self.experiment_id,
                        sensor_id=safety.sensor_id,
                        metric=safety.metric,
                        observed_value=pt.value,
                        aborted=safety.abort_experiment,
                        response_records=response_records,
                    )
                )
                if safety.abort_experiment:
                    self.abort_event.set()
                    return True
        return False

    async def _poll_loop(self) -> None:
        while self._running and not self.abort_event.is_set():
            aborted = await self.check_once()
            if aborted:
                break
            await asyncio.sleep(self.poll_interval_s)


@dataclass
class ApprovalDecision:
    """Operator decision on a human-in-the-loop action gate."""

    action_id: str
    approved: bool
    operator_id: str = "operator"
    parameter_overrides: Dict[str, Any] = field(default_factory=dict)
    comment: str = ""
    decided_at: datetime = field(default_factory=utc_now)


class HumanInTheLoopGate:
    """Manages operator confirmation gates and parameter overrides for critical actions."""

    def __init__(self, default_auto_approve: bool = False) -> None:
        self.default_auto_approve = default_auto_approve
        self._pre_registered_decisions: Dict[str, ApprovalDecision] = {}
        self.decision_history: List[ApprovalDecision] = []

    def register_decision(
        self,
        action_id: str,
        approved: bool,
        operator_id: str = "lead_scientist",
        parameter_overrides: Optional[Dict[str, Any]] = None,
        comment: str = "",
    ) -> ApprovalDecision:
        """Pre-register or submit an operator approval/rejection decision for an action_id."""
        decision = ApprovalDecision(
            action_id=action_id,
            approved=approved,
            operator_id=operator_id,
            parameter_overrides=dict(parameter_overrides or {}),
            comment=comment,
        )
        self._pre_registered_decisions[action_id] = decision
        return decision

    def evaluate_gate(self, action: PlanAction, context: Dict[str, Any]) -> bool:
        """Callback compatible with ExperimentController(human_confirmation_callback=...)."""
        decision = self._pre_registered_decisions.get(action.action_id)
        if decision is None:
            decision = ApprovalDecision(
                action_id=action.action_id,
                approved=self.default_auto_approve,
                operator_id="policy_default",
                comment="Auto-evaluated by default gate policy.",
            )

        if decision.approved and decision.parameter_overrides:
            action.parameters.update(deepcopy(decision.parameter_overrides))
            if "parameters" in context and isinstance(context["parameters"], dict):
                context["parameters"].update(deepcopy(decision.parameter_overrides))

        self.decision_history.append(decision)
        return decision.approved
