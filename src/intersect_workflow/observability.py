"""Scientific Data Lineage (W3C PROV-O), Distributed Tracing & Prometheus Metrics (Sprint 3).

Implements:
- TraceSpan & ObservabilityCollector: Captures W3C-compatible trace/span hierarchy
  across workflows, experiments, actions, retries, and safety events, and exports
  Prometheus text-format metrics (/metrics).
- ProvenanceGraphBuilder: Generates W3C PROV-O compliant scientific data lineage
  graphs (entities, activities, agents, wasGeneratedBy, used, wasDerivedFrom,
  wasAttributedTo, wasInformedBy) from a WorkflowExecutionResult, plus Mermaid
  diagram rendering.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from .models import ExecutionStatus, WorkflowExecutionResult, utc_now


@dataclass
class TraceSpan:
    """W3C-compatible execution trace span for workflow, experiment, or action steps."""

    trace_id: str
    span_id: str
    parent_span_id: Optional[str]
    name: str
    kind: str  # WORKFLOW, EXPERIMENT, ACTION, DOE_ITERATION
    status: str
    started_at: datetime
    completed_at: datetime
    attributes: Dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> float:
        delta = (self.completed_at - self.started_at).total_seconds() * 1000.0
        return round(max(0.0, delta), 3)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "kind": self.kind,
            "status": self.status,
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat(),
            "duration_ms": self.duration_ms,
            "attributes": dict(self.attributes),
        }


class ObservabilityCollector:
    """Collects distributed traces and exports Prometheus exposition metrics."""

    def __init__(self) -> None:
        self.spans: List[TraceSpan] = []
        self.workflows_total: Dict[str, int] = {}
        self.experiments_total: Dict[str, int] = {}
        self.actions_total: int = 0
        self.safety_events_total: int = 0
        self.steering_events_total: int = 0
        self.doe_iterations_total: int = 0

    def record_workflow_execution(
        self,
        result: WorkflowExecutionResult,
        run_id: Optional[str] = None,
    ) -> str:
        """Ingest a WorkflowExecutionResult into trace spans and Prometheus counters."""
        trace_id = uuid.uuid4().hex
        wf_span_id = uuid.uuid4().hex[:16]
        wf_status = result.status.value
        self.workflows_total[wf_status] = self.workflows_total.get(wf_status, 0) + 1
        self.doe_iterations_total += len(result.workflow_doe_iterations)

        self.spans.append(
            TraceSpan(
                trace_id=trace_id,
                span_id=wf_span_id,
                parent_span_id=None,
                name=f"workflow:{result.workflow_id}",
                kind="WORKFLOW",
                status=wf_status,
                started_at=result.started_at,
                completed_at=result.completed_at,
                attributes={
                    "run_id": run_id or result.workflow_id,
                    "waves": len(result.execution_waves),
                },
            )
        )

        for exp_id, exp_res in result.experiment_results.items():
            exp_span_id = uuid.uuid4().hex[:16]
            e_status = exp_res.status.value
            self.experiments_total[e_status] = self.experiments_total.get(e_status, 0) + 1
            self.safety_events_total += len(exp_res.safety_events)
            self.steering_events_total += len(exp_res.steering_events)
            self.doe_iterations_total += len(exp_res.doe_iterations)

            self.spans.append(
                TraceSpan(
                    trace_id=trace_id,
                    span_id=exp_span_id,
                    parent_span_id=wf_span_id,
                    name=f"experiment:{exp_id}",
                    kind="EXPERIMENT",
                    status=e_status,
                    started_at=exp_res.started_at,
                    completed_at=exp_res.completed_at,
                    attributes={
                        "control_strategy": exp_res.control_strategy.value,
                        "doe_iterations": len(exp_res.doe_iterations),
                        "steering_events": len(exp_res.steering_events),
                        "safety_events": len(exp_res.safety_events),
                    },
                )
            )

            for act_rec in exp_res.action_records:
                self.actions_total += 1
                self.spans.append(
                    TraceSpan(
                        trace_id=trace_id,
                        span_id=uuid.uuid4().hex[:16],
                        parent_span_id=exp_span_id,
                        name=f"action:{act_rec.action_id}",
                        kind="ACTION",
                        status=act_rec.status.value,
                        started_at=act_rec.started_at,
                        completed_at=act_rec.completed_at,
                        attributes={
                            "target_id": act_rec.target_id,
                            "operation": act_rec.operation,
                            "phase": act_rec.phase.value,
                        },
                    )
                )

        return trace_id

    def render_prometheus_metrics(
        self,
        extra_gauges: Optional[Dict[str, float]] = None,
    ) -> str:
        """Render all collected telemetry and operational counters in Prometheus text format."""
        lines = [
            "# HELP intersect_workflows_total Total multi-experiment workflows executed by status.",
            "# TYPE intersect_workflows_total counter",
        ]
        if not self.workflows_total:
            lines.append('intersect_workflows_total{status="COMPLETED"} 0')
        for status, count in sorted(self.workflows_total.items()):
            lines.append(f'intersect_workflows_total{{status="{status}"}} {count}')

        lines.extend(
            [
                "# HELP intersect_experiments_total Total individual experiments executed by status.",
                "# TYPE intersect_experiments_total counter",
            ]
        )
        for status, count in sorted(self.experiments_total.items()):
            lines.append(f'intersect_experiments_total{{status="{status}"}} {count}')

        lines.extend(
            [
                "# HELP intersect_actions_executed_total Total hardware plan actions dispatched.",
                "# TYPE intersect_actions_executed_total counter",
                f"intersect_actions_executed_total {self.actions_total}",
                "# HELP intersect_safety_events_total Total safety condition interlock triggers.",
                "# TYPE intersect_safety_events_total counter",
                f"intersect_safety_events_total {self.safety_events_total}",
                "# HELP intersect_steering_events_total Total closed-loop in-experiment steering adaptations.",
                "# TYPE intersect_steering_events_total counter",
                f"intersect_steering_events_total {self.steering_events_total}",
                "# HELP intersect_doe_iterations_total Total Design of Experiments optimization iterations.",
                "# TYPE intersect_doe_iterations_total counter",
                f"intersect_doe_iterations_total {self.doe_iterations_total}",
                "# HELP intersect_trace_spans_recorded_total Total W3C trace spans recorded.",
                "# TYPE intersect_trace_spans_recorded_total counter",
                f"intersect_trace_spans_recorded_total {len(self.spans)}",
            ]
        )

        if extra_gauges:
            for metric_name, val in sorted(extra_gauges.items()):
                lines.append(f"# TYPE {metric_name} gauge")
                lines.append(f"{metric_name} {val}")

        return "\n".join(lines) + "\n"


class ProvenanceGraphBuilder:
    """Builds a W3C PROV-O compliant scientific data lineage graph from workflow execution."""

    @staticmethod
    def build_prov_document(
        result: WorkflowExecutionResult,
        run_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return a W3C PROV-JSON / JSON-LD document representing full data lineage."""
        effective_run_id = run_id or result.workflow_id
        entities: Dict[str, Dict[str, Any]] = {}
        activities: Dict[str, Dict[str, Any]] = {}
        agents: Dict[str, Dict[str, Any]] = {
            "agent:multi_experiment_workflow_controller": {
                "prov:type": "prov:SoftwareAgent",
                "prov:label": "INTERSECT MultiExperimentWorkflowController",
            }
        }
        was_generated_by: List[Dict[str, str]] = []
        used: List[Dict[str, str]] = []
        was_derived_from: List[Dict[str, str]] = []
        was_associated_with: List[Dict[str, str]] = []
        was_informed_by: List[Dict[str, str]] = []

        # Track artifact key -> entity_id for derivation edges across waves
        artifact_producer_entity: Dict[str, str] = {}

        for wave_idx, wave in enumerate(result.execution_waves):
            for exp_id in wave:
                exp_res = result.experiment_results.get(exp_id)
                if exp_res is None:
                    continue

                act_id = f"activity:{effective_run_id}:{exp_id}"
                ctrl_agent_id = f"agent:controller:{exp_res.control_strategy.value.lower()}"
                agents[ctrl_agent_id] = {
                    "prov:type": "prov:SoftwareAgent",
                    "prov:label": exp_res.control_strategy.value,
                }
                activities[act_id] = {
                    "prov:type": "intersect:ExperimentExecution",
                    "prov:label": exp_res.name,
                    "intersect:status": exp_res.status.value,
                    "intersect:wave": wave_idx + 1,
                    "intersect:parameters": dict(exp_res.parameters_final),
                    "prov:startTime": exp_res.started_at.isoformat(),
                    "prov:endTime": exp_res.completed_at.isoformat(),
                }
                was_associated_with.append(
                    {"prov:activity": act_id, "prov:agent": ctrl_agent_id}
                )

                # Register hardware target agents used by actions
                for a_rec in exp_res.action_records:
                    hw_agent = f"agent:hardware:{a_rec.target_id}"
                    agents.setdefault(
                        hw_agent,
                        {
                            "prov:type": "intersect:HardwareSubsystem",
                            "prov:label": a_rec.target_id,
                        },
                    )
                    was_associated_with.append(
                        {"prov:activity": act_id, "prov:agent": hw_agent}
                    )

                # Create PROV Entities for every artifact produced by this experiment
                produced_entities: List[str] = []
                for art_key, art_val in exp_res.artifacts.items():
                    if art_key == "metrics":
                        continue
                    ent_id = f"entity:{effective_run_id}:{exp_id}:{art_key}"
                    entities[ent_id] = {
                        "prov:type": "intersect:ScientificArtifact",
                        "prov:label": art_key,
                        "intersect:value": art_val,
                        "intersect:producer_experiment": exp_id,
                    }
                    was_generated_by.append(
                        {"prov:entity": ent_id, "prov:activity": act_id}
                    )
                    produced_entities.append(ent_id)

                # Link derivations from previous waves' artifacts
                if wave_idx > 0:
                    prev_wave_exps = result.execution_waves[wave_idx - 1]
                    for prev_exp_id in prev_wave_exps:
                        prev_act_id = f"activity:{effective_run_id}:{prev_exp_id}"
                        if prev_act_id in activities:
                            was_informed_by.append(
                                {"prov:informed": act_id, "prov:informant": prev_act_id}
                            )
                        for prev_art_key, prev_ent_id in list(artifact_producer_entity.items()):
                            if f":{prev_exp_id}:" in prev_ent_id:
                                used.append(
                                    {"prov:activity": act_id, "prov:entity": prev_ent_id}
                                )
                                for new_ent_id in produced_entities:
                                    was_derived_from.append(
                                        {
                                            "prov:generatedEntity": new_ent_id,
                                            "prov:usedEntity": prev_ent_id,
                                        }
                                    )

                for ent_id in produced_entities:
                    art_key = ent_id.rsplit(":", 1)[-1]
                    artifact_producer_entity[art_key] = ent_id

        return {
            "@context": {
                "prov": "http://www.w3.org/ns/prov#",
                "intersect": "https://intersect.ornl.gov/ns/prov#",
            },
            "run_id": effective_run_id,
            "workflow_id": result.workflow_id,
            "entity": entities,
            "activity": activities,
            "agent": agents,
            "wasGeneratedBy": was_generated_by,
            "used": used,
            "wasDerivedFrom": was_derived_from,
            "wasAssociatedWith": was_associated_with,
            "wasInformedBy": was_informed_by,
            "mermaid_diagram": ProvenanceGraphBuilder.to_mermaid(result),
        }

    @staticmethod
    def to_mermaid(result: WorkflowExecutionResult) -> str:
        """Render a Mermaid flowchart of the workflow execution and artifact lineage."""
        lines = ["flowchart TD"]
        for exp_id, exp_res in result.experiment_results.items():
            status_badge = exp_res.status.value
            strat = exp_res.control_strategy.value.replace("EXPERIMENT_", "")
            lines.append(
                f'    {exp_id}["{exp_id} ({strat}: {status_badge})"]'
            )
            for art_key in sorted(exp_res.artifacts.keys()):
                if art_key == "metrics":
                    continue
                node_id = f"art_{exp_id}_{art_key}"
                lines.append(f'    {node_id}(["Artifact: {art_key}"])')
                lines.append(f"    {exp_id} --> {node_id}")

        for i in range(len(result.execution_waves) - 1):
            for up_id in result.execution_waves[i]:
                for down_id in result.execution_waves[i + 1]:
                    lines.append(f"    {up_id} -.-> {down_id}")

        return "\n".join(lines)
