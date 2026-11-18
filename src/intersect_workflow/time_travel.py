"""Time-Travel Execution Debugger, Counterfactual Simulator & Blueprint Versioning (Sprint 6).

Implements:
- WorkflowVersionRepository: Git-style content-addressable version control for
  MultiExperimentWorkflowPlan blueprints with semantic diffing across vertices,
  dependencies, and parameters.
- ExecutionTimeTravelDebugger: Step-by-step chronological timeline indexer allowing
  operators to seek to any step_index and inspect accumulated artifacts, active
  parameters, telemetry, and steering/safety events at that exact moment.
- CounterfactualWhatIfSimulator: Executes alternative workflow policy/parameter
  scenarios side-by-side on isolated hardware registries and ranks them across
  scientific yield, safety margin, and Green Chemistry E-Factor.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from .hardware import HardwareRegistry
from .models import MultiExperimentWorkflowPlan, WorkflowExecutionResult, utc_now
from .persistence import WorkflowBlueprintSerializer
from .sustainability import GreenChemistryAccountant
from .workflow import MultiExperimentWorkflowController


@dataclass(frozen=True)
class BlueprintVersionCommit:
    """Immutable version commit of a MultiExperimentWorkflowPlan blueprint."""

    commit_hash: str
    parent_hash: Optional[str]
    author: str
    message: str
    blueprint_dict: Dict[str, Any]
    committed_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "commit_hash": self.commit_hash,
            "parent_hash": self.parent_hash,
            "author": self.author,
            "message": self.message,
            "workflow_id": self.blueprint_dict.get("workflow_id"),
            "committed_at": self.committed_at.isoformat(),
        }


@dataclass
class BlueprintSemanticDiff:
    """Semantic diff between two committed MultiExperimentWorkflowPlan versions."""

    base_commit: str
    target_commit: str
    added_experiments: List[str]
    removed_experiments: List[str]
    parameter_changes: Dict[str, Dict[str, Dict[str, Any]]]
    dependency_changes: Dict[str, List[str]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "base_commit": self.base_commit,
            "target_commit": self.target_commit,
            "added_experiments": self.added_experiments,
            "removed_experiments": self.removed_experiments,
            "parameter_changes": self.parameter_changes,
            "dependency_changes": self.dependency_changes,
        }


class WorkflowVersionRepository:
    """Git-style content-addressable repository for workflow blueprints."""

    def __init__(self) -> None:
        self.commits_by_hash: Dict[str, BlueprintVersionCommit] = {}
        self.history: List[BlueprintVersionCommit] = []

    def commit(
        self,
        plan: MultiExperimentWorkflowPlan,
        author: str = "lead_pi",
        message: str = "Update workflow blueprint",
    ) -> BlueprintVersionCommit:
        bp_dict = WorkflowBlueprintSerializer.to_dict(plan)
        parent = self.history[-1].commit_hash if self.history else None
        canonical = json.dumps(
            {"parent": parent, "blueprint": bp_dict, "message": message},
            sort_keys=True,
        ).encode("utf-8")
        commit_hash = hashlib.sha256(canonical).hexdigest()[:12]
        commit_obj = BlueprintVersionCommit(
            commit_hash=commit_hash,
            parent_hash=parent,
            author=author,
            message=message,
            blueprint_dict=bp_dict,
        )
        self.commits_by_hash[commit_hash] = commit_obj
        self.history.append(commit_obj)
        return commit_obj

    def checkout(self, commit_hash: str) -> MultiExperimentWorkflowPlan:
        if commit_hash not in self.commits_by_hash:
            raise KeyError(f"Unknown blueprint commit '{commit_hash}'")
        return WorkflowBlueprintSerializer.from_dict(
            self.commits_by_hash[commit_hash].blueprint_dict
        )

    def diff(self, base_hash: str, target_hash: str) -> BlueprintSemanticDiff:
        if base_hash not in self.commits_by_hash or target_hash not in self.commits_by_hash:
            raise KeyError("Both base_hash and target_hash must exist in repository.")
        base_bp = self.commits_by_hash[base_hash].blueprint_dict
        target_bp = self.commits_by_hash[target_hash].blueprint_dict

        base_exps = set(base_bp.get("experiments", {}).keys())
        target_exps = set(target_bp.get("experiments", {}).keys())
        added = sorted(target_exps - base_exps)
        removed = sorted(base_exps - target_exps)

        param_changes: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for exp_id in sorted(base_exps & target_exps):
            b_params = base_bp["experiments"][exp_id].get("parameters", {})
            t_params = target_bp["experiments"][exp_id].get("parameters", {})
            all_keys = sorted(set(b_params.keys()) | set(t_params.keys()))
            exp_diff: Dict[str, Dict[str, Any]] = {}
            for k in all_keys:
                if b_params.get(k) != t_params.get(k):
                    exp_diff[k] = {"before": b_params.get(k), "after": t_params.get(k)}
            if exp_diff:
                param_changes[exp_id] = exp_diff

        base_deps = {
            f"{d['upstream_id']}->{d['downstream_id']}"
            for d in base_bp.get("dependencies", [])
        }
        target_deps = {
            f"{d['upstream_id']}->{d['downstream_id']}"
            for d in target_bp.get("dependencies", [])
        }

        return BlueprintSemanticDiff(
            base_commit=base_hash,
            target_commit=target_hash,
            added_experiments=added,
            removed_experiments=removed,
            parameter_changes=param_changes,
            dependency_changes={
                "added": sorted(target_deps - base_deps),
                "removed": sorted(base_deps - target_deps),
            },
        )


@dataclass
class ExecutionTimelineFrame:
    """Single step snapshot in the ExecutionTimeTravelDebugger timeline."""

    step_index: int
    event_kind: str  # "ACTION", "STEERING", "SAFETY", "EXPERIMENT_COMPLETED"
    experiment_id: str
    summary: str
    active_parameters: Dict[str, Any]
    accumulated_artifacts: Dict[str, Any]
    latest_metrics: Dict[str, float]
    timestamp: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_index": self.step_index,
            "event_kind": self.event_kind,
            "experiment_id": self.experiment_id,
            "summary": self.summary,
            "active_parameters": deepcopy(self.active_parameters),
            "accumulated_artifacts": deepcopy(self.accumulated_artifacts),
            "latest_metrics": dict(self.latest_metrics),
            "timestamp": self.timestamp,
        }


class ExecutionTimeTravelDebugger:
    """Reconstructs a step-by-step time-travel timeline from a WorkflowExecutionResult."""

    @staticmethod
    def build_timeline(result: WorkflowExecutionResult) -> List[ExecutionTimelineFrame]:
        frames: List[ExecutionTimelineFrame] = []
        step_idx = 0
        accumulated_artifacts: Dict[str, Any] = {}
        latest_metrics: Dict[str, float] = {}

        for wave in result.execution_waves:
            for exp_id in wave:
                exp_res = result.experiment_results.get(exp_id)
                if exp_res is None:
                    continue
                current_params = deepcopy(exp_res.parameters_final)

                for act in exp_res.action_records:
                    if "artifacts" in act.output and isinstance(act.output["artifacts"], dict):
                        accumulated_artifacts.update(deepcopy(act.output["artifacts"]))
                    if "metrics" in act.output and isinstance(act.output["metrics"], dict):
                        for mk, mv in act.output["metrics"].items():
                            if isinstance(mv, (int, float)):
                                latest_metrics[mk] = float(mv)
                    frames.append(
                        ExecutionTimelineFrame(
                            step_index=step_idx,
                            event_kind="ACTION",
                            experiment_id=exp_id,
                            summary=f"{exp_id}:{act.action_id} ({act.operation} on {act.target_id})",
                            active_parameters=deepcopy(act.parameters_used),
                            accumulated_artifacts=deepcopy(accumulated_artifacts),
                            latest_metrics=dict(latest_metrics),
                            timestamp=act.completed_at.isoformat(),
                        )
                    )
                    step_idx += 1

                for steer in exp_res.steering_events:
                    latest_metrics[steer.metric] = steer.observed_value
                    frames.append(
                        ExecutionTimelineFrame(
                            step_index=step_idx,
                            event_kind="STEERING",
                            experiment_id=exp_id,
                            summary=f"Steering rule '{steer.rule_id}' fired at {steer.metric}={steer.observed_value}",
                            active_parameters=deepcopy(current_params),
                            accumulated_artifacts=deepcopy(accumulated_artifacts),
                            latest_metrics=dict(latest_metrics),
                            timestamp=steer.timestamp.isoformat(),
                        )
                    )
                    step_idx += 1

                for safe in exp_res.safety_events:
                    latest_metrics[safe.metric] = safe.observed_value
                    frames.append(
                        ExecutionTimelineFrame(
                            step_index=step_idx,
                            event_kind="SAFETY",
                            experiment_id=exp_id,
                            summary=f"Safety condition '{safe.safety_id}' triggered at {safe.metric}={safe.observed_value}",
                            active_parameters=deepcopy(current_params),
                            accumulated_artifacts=deepcopy(accumulated_artifacts),
                            latest_metrics=dict(latest_metrics),
                            timestamp=safe.timestamp.isoformat(),
                        )
                    )
                    step_idx += 1

                accumulated_artifacts.update(
                    {k: v for k, v in exp_res.artifacts.items() if k != "metrics"}
                )
                frames.append(
                    ExecutionTimelineFrame(
                        step_index=step_idx,
                        event_kind="EXPERIMENT_COMPLETED",
                        experiment_id=exp_id,
                        summary=f"Experiment '{exp_id}' finished with status {exp_res.status.value}",
                        active_parameters=deepcopy(current_params),
                        accumulated_artifacts=deepcopy(accumulated_artifacts),
                        latest_metrics=dict(latest_metrics),
                        timestamp=exp_res.completed_at.isoformat(),
                    )
                )
                step_idx += 1

        return frames

    @classmethod
    def seek(
        cls,
        result: WorkflowExecutionResult,
        step_index: int,
    ) -> ExecutionTimelineFrame:
        timeline = cls.build_timeline(result)
        if not timeline:
            raise ValueError("Timeline is empty.")
        clamped = max(0, min(step_index, len(timeline) - 1))
        return timeline[clamped]


@dataclass
class CounterfactualScenario:
    """Candidate scenario for counterfactual What-If simulation."""

    scenario_id: str
    description: str
    parameter_overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    enable_doe: bool = False


class CounterfactualWhatIfSimulator:
    """Executes multiple candidate scenarios on isolated Digital Twins and ranks outcomes."""

    def __init__(self, registry_factory: Callable[[], HardwareRegistry]) -> None:
        self.registry_factory = registry_factory

    async def compare_scenarios(
        self,
        plan_factory: Callable[[bool], MultiExperimentWorkflowPlan],
        scenarios: List[CounterfactualScenario],
    ) -> Dict[str, Any]:
        accountant = GreenChemistryAccountant()
        outcomes: List[Dict[str, Any]] = []

        for scen in scenarios:
            reg = self.registry_factory()
            plan = plan_factory(scen.enable_doe)
            for exp_id, overrides in scen.parameter_overrides.items():
                if exp_id in plan.experiments:
                    plan.experiments[exp_id].parameters.update(deepcopy(overrides))

            ctrl = MultiExperimentWorkflowController(registry=reg)
            res = await ctrl.execute_workflow(plan, run_id=f"whatif-{scen.scenario_id}")
            green = accountant.evaluate_workflow_run(
                res, run_id=scen.scenario_id, deduct_inventory=False
            )
            synth = res.experiment_results.get("synthesis")
            yield_pct = (
                float(synth.artifacts.get("conversion_yield_pct", 0.0)) if synth else 0.0
            )
            peak_pressure = (
                float(synth.artifacts.get("metrics", {}).get("pressure_bar", 0.0))
                if synth
                else 0.0
            )
            # Composite utility score: high yield, low E-Factor, high safety margin
            utility_score = round(
                yield_pct - 0.5 * green.e_factor - 2.0 * peak_pressure, 2
            )
            outcomes.append(
                {
                    "scenario_id": scen.scenario_id,
                    "description": scen.description,
                    "status": res.status.value,
                    "conversion_yield_pct": yield_pct,
                    "peak_pressure_bar": peak_pressure,
                    "e_factor": round(green.e_factor, 2),
                    "total_cost_usd": green.total_campaign_cost_usd,
                    "utility_score": utility_score,
                }
            )

        ranked = sorted(outcomes, key=lambda o: -o["utility_score"])
        return {
            "recommended_scenario_id": ranked[0]["scenario_id"] if ranked else None,
            "scenarios_evaluated": len(ranked),
            "ranked_outcomes": ranked,
        }
