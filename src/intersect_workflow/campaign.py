"""Workflow Static Analyzer, Dry-Run Simulator & Campaign Queue Scheduler (Sprint 4).

Implements:
- StaticAnalysisReport & WorkflowStaticAnalyzer: Pre-flight static verification of
  MultiExperimentWorkflowPlans against a HardwareRegistry (DAG structure, capability
  resolution, safety interlock coverage, HITL inventory, and critical-path speedup).
- CampaignItem, CampaignExecutionSummary & CampaignQueueScheduler: Priority-ordered
  multi-workflow campaign queue with pre-flight checks and cryptographic audit logging.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from .hardware import HardwareRegistry
from .models import (
    ExecutionStatus,
    MultiExperimentWorkflowPlan,
    TargetComponentType,
    WorkflowExecutionResult,
    utc_now,
)
from .security import TamperEvidentAuditChain
from .workflow import DAGValidationError, MultiExperimentWorkflowController, WorkflowDAG


@dataclass
class StaticAnalysisReport:
    """Pre-flight static verification and critical-path analysis report."""

    workflow_id: str
    valid: bool
    execution_waves: List[List[str]]
    total_experiments: int
    total_actions: int
    missing_targets: List[str]
    safety_monitored_experiments: List[str]
    unmonitored_instrument_experiments: List[str]
    hitl_gated_actions: List[str]
    estimated_serial_ms: float
    estimated_critical_path_ms: float
    parallelism_speedup_factor: float
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "valid": self.valid,
            "execution_waves": self.execution_waves,
            "total_experiments": self.total_experiments,
            "total_actions": self.total_actions,
            "missing_targets": self.missing_targets,
            "safety_monitored_experiments": self.safety_monitored_experiments,
            "unmonitored_instrument_experiments": self.unmonitored_instrument_experiments,
            "hitl_gated_actions": self.hitl_gated_actions,
            "estimated_serial_ms": self.estimated_serial_ms,
            "estimated_critical_path_ms": self.estimated_critical_path_ms,
            "parallelism_speedup_factor": self.parallelism_speedup_factor,
            "errors": self.errors,
            "warnings": self.warnings,
        }


class WorkflowStaticAnalyzer:
    """Performs static pre-flight verification and critical-path estimation on a workflow plan."""

    DEFAULT_ACTION_COST_MS: Dict[TargetComponentType, float] = {
        TargetComponentType.INSTRUMENT: 120.0,
        TargetComponentType.ROBOT: 90.0,
        TargetComponentType.ACTUATOR: 30.0,
        TargetComponentType.SENSOR: 15.0,
        TargetComponentType.CONTROLLER: 10.0,
    }

    @classmethod
    def analyze(
        cls,
        workflow_plan: MultiExperimentWorkflowPlan,
        registry: HardwareRegistry,
    ) -> StaticAnalysisReport:
        errors: List[str] = []
        warnings: List[str] = []
        missing_targets: List[str] = []
        safety_monitored: List[str] = []
        unmonitored_instrument_exps: List[str] = []
        hitl_actions: List[str] = []

        # 1. Validate DAG topology
        waves: List[List[str]] = []
        try:
            dag = WorkflowDAG(
                experiment_ids=set(workflow_plan.experiments.keys()),
                dependencies=workflow_plan.dependencies,
            )
            waves = dag.topological_waves()
        except DAGValidationError as exc:
            errors.append(str(exc))

        # 2. Validate each experiment and its target capabilities
        exp_durations_ms: Dict[str, float] = {}
        total_actions = len(workflow_plan.pre_workflow_actions) + len(
            workflow_plan.post_workflow_actions
        )

        for action in workflow_plan.pre_workflow_actions + workflow_plan.post_workflow_actions:
            if not cls._target_exists(action.target_type, action.target_id, registry):
                missing_targets.append(f"{action.target_type.value}:{action.target_id}")

        for exp_id, exp in workflow_plan.experiments.items():
            try:
                exp.validate()
            except ValueError as exc:
                errors.append(str(exc))

            if exp.safety_conditions:
                safety_monitored.append(exp_id)
                for sc in exp.safety_conditions:
                    if sc.sensor_id not in registry.sensors:
                        missing_targets.append(f"SENSOR:{sc.sensor_id}")

            uses_instrument = any(
                a.target_type == TargetComponentType.INSTRUMENT for a in exp.actions
            )
            if uses_instrument and not exp.safety_conditions:
                unmonitored_instrument_exps.append(exp_id)
                warnings.append(
                    f"Experiment '{exp_id}' operates an Instrument without a SafetyCondition interlock."
                )

            exp_cost = 0.0
            for action in exp.actions:
                total_actions += 1
                exp_cost += cls.DEFAULT_ACTION_COST_MS.get(action.target_type, 25.0)
                if action.requires_human_confirmation:
                    hitl_actions.append(f"{exp_id}.{action.action_id}")
                if not cls._target_exists(action.target_type, action.target_id, registry):
                    missing_targets.append(f"{action.target_type.value}:{action.target_id}")

            iters = exp.doe_policy.max_iterations if exp.doe_policy else 1
            exp_durations_ms[exp_id] = exp_cost * max(1, iters)

        unique_missing = sorted(set(missing_targets))
        if unique_missing:
            errors.append(
                f"Workflow references unregistered hardware targets: {unique_missing}"
            )

        serial_ms = round(sum(exp_durations_ms.values()), 2)
        critical_path_ms = round(
            sum(
                max((exp_durations_ms.get(eid, 0.0) for eid in wave), default=0.0)
                for wave in waves
            ),
            2,
        )
        speedup = (
            round(serial_ms / critical_path_ms, 2) if critical_path_ms > 0 else 1.0
        )

        return StaticAnalysisReport(
            workflow_id=workflow_plan.workflow_id,
            valid=(len(errors) == 0),
            execution_waves=waves,
            total_experiments=len(workflow_plan.experiments),
            total_actions=total_actions,
            missing_targets=unique_missing,
            safety_monitored_experiments=sorted(safety_monitored),
            unmonitored_instrument_experiments=sorted(unmonitored_instrument_exps),
            hitl_gated_actions=sorted(hitl_actions),
            estimated_serial_ms=serial_ms,
            estimated_critical_path_ms=critical_path_ms,
            parallelism_speedup_factor=speedup,
            errors=errors,
            warnings=warnings,
        )

    @staticmethod
    def _target_exists(
        target_type: TargetComponentType,
        target_id: str,
        registry: HardwareRegistry,
    ) -> bool:
        if target_type == TargetComponentType.ACTUATOR:
            return target_id in registry.actuators
        if target_type == TargetComponentType.SENSOR:
            return target_id in registry.sensors
        if target_type == TargetComponentType.INSTRUMENT:
            return target_id in registry.instruments
        if target_type == TargetComponentType.ROBOT:
            return target_id in registry.robots
        return True


@dataclass
class CampaignItem:
    """Single workflow entry inside a multi-workflow campaign."""

    run_id: str
    workflow_plan: MultiExperimentWorkflowPlan
    priority: int = 1
    parameter_overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)


@dataclass
class CampaignExecutionSummary:
    """Aggregated outcome of executing a multi-workflow campaign."""

    campaign_id: str
    name: str
    status: ExecutionStatus
    total_runs: int
    completed_runs: int
    failed_runs: int
    static_reports: Dict[str, Dict[str, Any]]
    run_results: Dict[str, WorkflowExecutionResult]
    ledger_verified: bool
    started_at: datetime = field(default_factory=utc_now)
    completed_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "campaign_id": self.campaign_id,
            "name": self.name,
            "status": self.status.value,
            "total_runs": self.total_runs,
            "completed_runs": self.completed_runs,
            "failed_runs": self.failed_runs,
            "static_reports": self.static_reports,
            "run_statuses": {
                rid: res.status.value for rid, res in self.run_results.items()
            },
            "ledger_verified": self.ledger_verified,
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat(),
        }


class CampaignQueueScheduler:
    """Priority-ordered multi-workflow campaign scheduler with pre-flight static verification."""

    def __init__(
        self,
        controller: MultiExperimentWorkflowController,
        audit_chain: Optional[TamperEvidentAuditChain] = None,
    ) -> None:
        self.controller = controller
        self.audit_chain = audit_chain or TamperEvidentAuditChain()
        self.campaigns: Dict[str, CampaignExecutionSummary] = {}

    async def execute_campaign(
        self,
        name: str,
        items: List[CampaignItem],
        campaign_id: Optional[str] = None,
        actor_id: str = "campaign_scheduler",
    ) -> CampaignExecutionSummary:
        """Perform pre-flight static analysis and execute all CampaignItems in priority order."""
        cid = campaign_id or f"campaign-{uuid.uuid4().hex[:8]}"
        started = utc_now()

        # Sort by highest priority first (descending priority integer)
        ordered = sorted(items, key=lambda item: -item.priority)
        static_reports: Dict[str, Dict[str, Any]] = {}
        run_results: Dict[str, WorkflowExecutionResult] = {}
        completed_count = 0
        failed_count = 0

        self.audit_chain.append_record(
            event_type="CAMPAIGN_STARTED",
            actor_id=actor_id,
            payload={"campaign_id": cid, "name": name, "item_count": len(ordered)},
        )

        for item in ordered:
            # Apply any campaign-level per-experiment parameter overrides before analysis/run
            for exp_id, overrides in item.parameter_overrides.items():
                if exp_id in item.workflow_plan.experiments:
                    item.workflow_plan.experiments[exp_id].parameters.update(overrides)

            report = WorkflowStaticAnalyzer.analyze(
                item.workflow_plan, self.controller.registry
            )
            static_reports[item.run_id] = report.to_dict()

            if not report.valid:
                failed_count += 1
                res = WorkflowExecutionResult(
                    workflow_id=item.workflow_plan.workflow_id,
                    name=item.workflow_plan.name,
                    status=ExecutionStatus.FAILED,
                    execution_waves=report.execution_waves,
                    experiment_results={},
                    error_message=f"Static pre-flight verification failed: {report.errors}",
                )
                run_results[item.run_id] = res
            else:
                res = await self.controller.execute_workflow(
                    item.workflow_plan, run_id=item.run_id
                )
                run_results[item.run_id] = res
                if res.status == ExecutionStatus.COMPLETED:
                    completed_count += 1
                else:
                    failed_count += 1

            self.audit_chain.append_record(
                event_type="CAMPAIGN_WORKFLOW_COMPLETED",
                actor_id=actor_id,
                payload={
                    "campaign_id": cid,
                    "run_id": item.run_id,
                    "status": res.status.value,
                },
            )

        ledger_ok, _ = self.audit_chain.verify_integrity()
        overall_status = (
            ExecutionStatus.COMPLETED
            if failed_count == 0
            else ExecutionStatus.FAILED
        )
        summary = CampaignExecutionSummary(
            campaign_id=cid,
            name=name,
            status=overall_status,
            total_runs=len(ordered),
            completed_runs=completed_count,
            failed_runs=failed_count,
            static_reports=static_reports,
            run_results=run_results,
            ledger_verified=ledger_ok,
            started_at=started,
            completed_at=utc_now(),
        )
        self.campaigns[cid] = summary
        return summary
