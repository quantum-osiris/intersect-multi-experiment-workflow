"""Declarative Workflow Serialization, Checkpointing & Audit Persistence (Sprint 2).

Implements:
- WorkflowBlueprintSerializer: Converts MultiExperimentWorkflowPlan <-> declarative
  JSON/dict blueprints with declarative safety/steering/condition rules.
- WorkflowCheckpointStore: SQLite-backed and JSON-exportable state store for saving
  experiment vertex completions, auditing telemetry/actions, and resuming interrupted
  multi-experiment workflows without re-running completed upstream vertices.
"""

from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from .models import (
    ActionExecutionRecord,
    ConditionPredicate,
    ControlStrategy,
    DependencyEdge,
    DoEIterationRecord,
    ExecutionPhase,
    ExecutionStatus,
    ExperimentExecutionResult,
    ExperimentPlan,
    MultiExperimentWorkflowPlan,
    PlanAction,
    SafetyCondition,
    SafetyEventRecord,
    SteeringEventRecord,
    SteeringRule,
    TargetComponentType,
    TelemetryPoint,
    WorkflowExecutionResult,
    utc_now,
)


def _compare_op(value: float, op: str, threshold: float) -> bool:
    if op == "<":
        return value < threshold
    if op == "<=":
        return value <= threshold
    if op == ">":
        return value > threshold
    if op == ">=":
        return value >= threshold
    if op == "==":
        return value == threshold
    raise ValueError(f"Unsupported comparison operator '{op}'")


class WorkflowBlueprintSerializer:
    """Declarative JSON/Dict serializer and loader for MultiExperimentWorkflowPlan."""

    @staticmethod
    def to_dict(plan: MultiExperimentWorkflowPlan) -> Dict[str, Any]:
        """Serialize a MultiExperimentWorkflowPlan into a JSON-compatible dictionary."""
        return {
            "workflow_id": plan.workflow_id,
            "name": plan.name,
            "pre_workflow_actions": [
                WorkflowBlueprintSerializer._action_to_dict(a)
                for a in plan.pre_workflow_actions
            ],
            "post_workflow_actions": [
                WorkflowBlueprintSerializer._action_to_dict(a)
                for a in plan.post_workflow_actions
            ],
            "dependencies": [
                {
                    "upstream_id": d.upstream_id,
                    "downstream_id": d.downstream_id,
                    "required_artifacts": sorted(d.required_artifacts),
                    "on_dependency_failure_actions": [
                        WorkflowBlueprintSerializer._action_to_dict(a)
                        for a in d.on_dependency_failure_actions
                    ],
                }
                for d in plan.dependencies
            ],
            "experiments": {
                exp_id: {
                    "experiment_id": exp.experiment_id,
                    "name": exp.name,
                    "control_strategy": exp.control_strategy.value,
                    "parameters": deepcopy(exp.parameters),
                    "actions": [
                        WorkflowBlueprintSerializer._action_to_dict(a) for a in exp.actions
                    ],
                    "metadata": deepcopy(exp.metadata),
                }
                for exp_id, exp in plan.experiments.items()
            },
        }

    @staticmethod
    def to_json(plan: MultiExperimentWorkflowPlan, indent: int = 2) -> str:
        """Serialize a MultiExperimentWorkflowPlan to a formatted JSON string."""
        return json.dumps(WorkflowBlueprintSerializer.to_dict(plan), indent=indent)

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> MultiExperimentWorkflowPlan:
        """Load a MultiExperimentWorkflowPlan from a declarative dictionary."""
        experiments: Dict[str, ExperimentPlan] = {}
        for exp_id, exp_data in data.get("experiments", {}).items():
            safety_conditions: List[SafetyCondition] = []
            for sc in exp_data.get("safety_conditions", []):
                op = sc.get("operator", "<")
                threshold = float(sc["threshold"])
                safety_conditions.append(
                    SafetyCondition(
                        safety_id=sc["safety_id"],
                        description=sc.get("description", ""),
                        sensor_id=sc["sensor_id"],
                        metric=sc["metric"],
                        is_safe=lambda val, _op=op, _th=threshold: _compare_op(
                            float(val), _op, _th
                        ),
                        response_actions=[
                            WorkflowBlueprintSerializer._action_from_dict(a)
                            for a in sc.get("response_actions", [])
                        ],
                        abort_experiment=bool(sc.get("abort_experiment", True)),
                    )
                )

            steering_rules: List[SteeringRule] = []
            for sr in exp_data.get("steering_rules", []):
                op = sr.get("operator", ">")
                threshold = float(sr["threshold"])
                updates = deepcopy(sr.get("parameter_updates", {}))
                steering_rules.append(
                    SteeringRule(
                        rule_id=sr["rule_id"],
                        description=sr.get("description", ""),
                        sensor_id=sr["sensor_id"],
                        metric=sr["metric"],
                        should_steer=lambda val, ctx, _op=op, _th=threshold: _compare_op(
                            float(val), _op, _th
                        ),
                        compute_parameter_updates=lambda val, ctx, _u=updates: deepcopy(_u),
                    )
                )

            experiments[exp_id] = ExperimentPlan(
                experiment_id=exp_data.get("experiment_id", exp_id),
                name=exp_data.get("name", exp_id),
                control_strategy=ControlStrategy(
                    exp_data.get("control_strategy", ControlStrategy.EXPERIMENT_CONTROL.value)
                ),
                parameters=deepcopy(exp_data.get("parameters", {})),
                actions=[
                    WorkflowBlueprintSerializer._action_from_dict(a)
                    for a in exp_data.get("actions", [])
                ],
                safety_conditions=safety_conditions,
                steering_rules=steering_rules,
                metadata=deepcopy(exp_data.get("metadata", {})),
            )

        dependencies = [
            DependencyEdge(
                upstream_id=d["upstream_id"],
                downstream_id=d["downstream_id"],
                required_artifacts=set(d.get("required_artifacts", [])),
                on_dependency_failure_actions=[
                    WorkflowBlueprintSerializer._action_from_dict(a)
                    for a in d.get("on_dependency_failure_actions", [])
                ],
            )
            for d in data.get("dependencies", [])
        ]

        return MultiExperimentWorkflowPlan(
            workflow_id=data["workflow_id"],
            name=data.get("name", data["workflow_id"]),
            experiments=experiments,
            dependencies=dependencies,
            pre_workflow_actions=[
                WorkflowBlueprintSerializer._action_from_dict(a)
                for a in data.get("pre_workflow_actions", [])
            ],
            post_workflow_actions=[
                WorkflowBlueprintSerializer._action_from_dict(a)
                for a in data.get("post_workflow_actions", [])
            ],
        )

    @staticmethod
    def from_json(raw_json: str) -> MultiExperimentWorkflowPlan:
        """Load a MultiExperimentWorkflowPlan from a JSON string."""
        return WorkflowBlueprintSerializer.from_dict(json.loads(raw_json))

    @staticmethod
    def _action_to_dict(action: PlanAction) -> Dict[str, Any]:
        return {
            "action_id": action.action_id,
            "name": action.name,
            "phase": action.phase.value,
            "target_type": action.target_type.value,
            "target_id": action.target_id,
            "operation": action.operation,
            "parameters": deepcopy(action.parameters),
            "requires_human_confirmation": action.requires_human_confirmation,
            "description": action.description,
        }

    @staticmethod
    def _action_from_dict(data: Dict[str, Any]) -> PlanAction:
        return PlanAction(
            action_id=data["action_id"],
            name=data.get("name", data["action_id"]),
            phase=ExecutionPhase(
                data.get("phase", ExecutionPhase.DURING_EXPERIMENT.value)
            ),
            target_type=TargetComponentType(data["target_type"]),
            target_id=data["target_id"],
            operation=data["operation"],
            parameters=deepcopy(data.get("parameters", {})),
            requires_human_confirmation=bool(
                data.get("requires_human_confirmation", False)
            ),
            description=data.get("description", ""),
        )


class WorkflowCheckpointStore:
    """SQLite-backed checkpoint and audit store for Multi-Experiment Workflows."""

    def __init__(self, db_path: Union[str, Path] = ":memory:") -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    audit_json TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS experiment_checkpoints (
                    run_id TEXT NOT NULL,
                    experiment_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    artifacts_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, experiment_id)
                )
                """
            )

    def save_experiment_checkpoint(
        self,
        run_id: str,
        exp_result: ExperimentExecutionResult,
    ) -> None:
        """Persist a single ExperimentExecutionResult checkpoint."""
        serialized = self._serialize_experiment_result(exp_result)
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO experiment_checkpoints
                (run_id, experiment_id, status, parameters_json, artifacts_json, result_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    exp_result.experiment_id,
                    exp_result.status.value,
                    json.dumps(exp_result.parameters_final),
                    json.dumps(exp_result.artifacts),
                    json.dumps(serialized),
                    utc_now().isoformat(),
                ),
            )

    def save_workflow_result(
        self,
        run_id: str,
        workflow_result: WorkflowExecutionResult,
    ) -> None:
        """Persist complete workflow execution result and all its experiment checkpoints."""
        for exp_res in workflow_result.experiment_results.values():
            self.save_experiment_checkpoint(run_id, exp_res)

        audit_dict = self.export_audit_dict(workflow_result, run_id=run_id)
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO workflow_runs
                (run_id, workflow_id, name, status, updated_at, audit_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    workflow_result.workflow_id,
                    workflow_result.name,
                    workflow_result.status.value,
                    utc_now().isoformat(),
                    json.dumps(audit_dict),
                ),
            )

    def load_completed_experiments(
        self,
        run_id: str,
    ) -> Dict[str, ExperimentExecutionResult]:
        """Load all COMPLETED experiment results for a given run_id to support workflow resume."""
        cursor = self._conn.execute(
            """
            SELECT experiment_id, result_json
            FROM experiment_checkpoints
            WHERE run_id = ? AND status = ?
            """,
            (run_id, ExecutionStatus.COMPLETED.value),
        )
        completed: Dict[str, ExperimentExecutionResult] = {}
        for exp_id, res_json in cursor.fetchall():
            completed[exp_id] = self._deserialize_experiment_result(json.loads(res_json))
        return completed

    def get_workflow_audit_log(self, run_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve the full JSON audit log for a persisted workflow run."""
        cursor = self._conn.execute(
            "SELECT audit_json FROM workflow_runs WHERE run_id = ?",
            (run_id,),
        )
        row = cursor.fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def export_audit_dict(
        result: WorkflowExecutionResult,
        run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Convert WorkflowExecutionResult into a comprehensive provenance/audit dictionary."""
        return {
            "run_id": run_id or result.workflow_id,
            "workflow_id": result.workflow_id,
            "name": result.name,
            "status": result.status.value,
            "execution_waves": result.execution_waves,
            "started_at": result.started_at.isoformat(),
            "completed_at": result.completed_at.isoformat(),
            "error_message": result.error_message,
            "experiments": {
                exp_id: WorkflowCheckpointStore._serialize_experiment_result(exp_res)
                for exp_id, exp_res in result.experiment_results.items()
            },
            "workflow_doe_iterations": [
                {
                    "iteration": d.iteration,
                    "parameters_used": d.parameters_used,
                    "metrics_observed": d.metrics_observed,
                    "objective_satisfied": d.objective_satisfied,
                    "proposed_next_parameters": d.proposed_next_parameters,
                }
                for d in result.workflow_doe_iterations
            ],
        }

    @staticmethod
    def _serialize_experiment_result(res: ExperimentExecutionResult) -> Dict[str, Any]:
        return {
            "experiment_id": res.experiment_id,
            "name": res.name,
            "control_strategy": res.control_strategy.value,
            "status": res.status.value,
            "parameters_final": res.parameters_final,
            "artifacts": res.artifacts,
            "error_message": res.error_message,
            "started_at": res.started_at.isoformat(),
            "completed_at": res.completed_at.isoformat(),
            "telemetry": [
                {
                    "source_id": t.source_id,
                    "metric": t.metric,
                    "value": t.value,
                    "unit": t.unit,
                    "phase": t.phase.value,
                    "timestamp": t.timestamp.isoformat(),
                    "metadata": t.metadata,
                }
                for t in res.telemetry
            ],
            "action_records": [
                {
                    "action_id": a.action_id,
                    "name": a.name,
                    "phase": a.phase.value,
                    "target_id": a.target_id,
                    "operation": a.operation,
                    "parameters_used": a.parameters_used,
                    "status": a.status.value,
                    "output": a.output,
                }
                for a in res.action_records
            ],
            "steering_events": [
                {
                    "rule_id": s.rule_id,
                    "experiment_id": s.experiment_id,
                    "sensor_id": s.sensor_id,
                    "metric": s.metric,
                    "observed_value": s.observed_value,
                    "updated_actions": s.updated_actions,
                }
                for s in res.steering_events
            ],
            "safety_events": [
                {
                    "safety_id": sf.safety_id,
                    "experiment_id": sf.experiment_id,
                    "sensor_id": sf.sensor_id,
                    "metric": sf.metric,
                    "observed_value": sf.observed_value,
                    "aborted": sf.aborted,
                }
                for sf in res.safety_events
            ],
            "doe_iterations": [
                {
                    "iteration": d.iteration,
                    "parameters_used": d.parameters_used,
                    "metrics_observed": d.metrics_observed,
                    "objective_satisfied": d.objective_satisfied,
                    "proposed_next_parameters": d.proposed_next_parameters,
                }
                for d in res.doe_iterations
            ],
        }

    @staticmethod
    def _deserialize_experiment_result(data: Dict[str, Any]) -> ExperimentExecutionResult:
        return ExperimentExecutionResult(
            experiment_id=data["experiment_id"],
            name=data["name"],
            control_strategy=ControlStrategy(data["control_strategy"]),
            status=ExecutionStatus(data["status"]),
            parameters_final=dict(data.get("parameters_final", {})),
            artifacts=dict(data.get("artifacts", {})),
            telemetry=[
                TelemetryPoint(
                    source_id=t["source_id"],
                    metric=t["metric"],
                    value=float(t["value"]),
                    unit=t["unit"],
                    phase=ExecutionPhase(t["phase"]),
                    timestamp=datetime.fromisoformat(t["timestamp"]),
                    metadata=dict(t.get("metadata", {})),
                )
                for t in data.get("telemetry", [])
            ],
            action_records=[
                ActionExecutionRecord(
                    action_id=a["action_id"],
                    name=a["name"],
                    phase=ExecutionPhase(a["phase"]),
                    target_id=a["target_id"],
                    operation=a["operation"],
                    parameters_used=dict(a.get("parameters_used", {})),
                    status=ExecutionStatus(a["status"]),
                    output=dict(a.get("output", {})),
                )
                for a in data.get("action_records", [])
            ],
            steering_events=[
                SteeringEventRecord(
                    rule_id=s["rule_id"],
                    experiment_id=s["experiment_id"],
                    sensor_id=s["sensor_id"],
                    metric=s["metric"],
                    observed_value=float(s["observed_value"]),
                    updated_actions=dict(s.get("updated_actions", {})),
                )
                for s in data.get("steering_events", [])
            ],
            safety_events=[
                SafetyEventRecord(
                    safety_id=sf["safety_id"],
                    experiment_id=sf["experiment_id"],
                    sensor_id=sf["sensor_id"],
                    metric=sf["metric"],
                    observed_value=float(sf["observed_value"]),
                    aborted=bool(sf["aborted"]),
                )
                for sf in data.get("safety_events", [])
            ],
            doe_iterations=[
                DoEIterationRecord(
                    iteration=int(d["iteration"]),
                    parameters_used=dict(d.get("parameters_used", {})),
                    metrics_observed=dict(d.get("metrics_observed", {})),
                    objective_satisfied=bool(d["objective_satisfied"]),
                    proposed_next_parameters=d.get("proposed_next_parameters"),
                )
                for d in data.get("doe_iterations", [])
            ],
            started_at=datetime.fromisoformat(data["started_at"]),
            completed_at=datetime.fromisoformat(data["completed_at"]),
            error_message=data.get("error_message"),
        )

    def close(self) -> None:
        self._conn.close()
