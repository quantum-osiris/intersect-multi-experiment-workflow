"""Hierarchical Sub-Workflows & Dynamic Conditional DAG Branching (Sprint 5).

Implements the INTERSECT Known Uses principle:
"Each of these experiments investigates different properties, where the overall
combination of the experiment results may be part of a bigger experiment that
encompasses them."

Components:
- SubWorkflowCompositeRunner: Encapsulates a child MultiExperimentWorkflowPlan so it
  can be executed as a single composite ExperimentPlan vertex inside a parent
  Multi-Experiment Workflow DAG, propagating all child artifacts and telemetry.
- ConditionalBranchSpec & DynamicBranchingWorkflowController: Supports runtime
  conditional branching (e.g., triggering an automated purification sub-workflow
  when purity < threshold, or bypassing optional branches without blocking
  downstream convergence vertices).
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

from .hardware import Actuator, HardwareRegistry, Instrument, Sensor
from .models import (
    ControlStrategy,
    DependencyEdge,
    ExecutionPhase,
    ExecutionStatus,
    ExperimentExecutionResult,
    ExperimentPlan,
    MultiExperimentWorkflowPlan,
    PlanAction,
    TargetComponentType,
    TelemetryPoint,
    WorkflowExecutionResult,
    utc_now,
)
from .workflow import MultiExperimentWorkflowController


class SubWorkflowCompositeRunner:
    """Wraps a child MultiExperimentWorkflowPlan as a composite ExperimentPlan vertex."""

    @staticmethod
    def register_subworkflow_instrument(
        registry: HardwareRegistry,
        sub_plan: MultiExperimentWorkflowPlan,
        instrument_id: Optional[str] = None,
    ) -> str:
        """Register a virtual composite Instrument that executes sub_plan when invoked."""
        inst_id = instrument_id or f"subworkflow_inst_{sub_plan.workflow_id}"
        status_sensor = Sensor(
            sensor_id=f"{inst_id}_completion_sensor",
            name=f"Sub-Workflow {sub_plan.name} Completion Rate Sensor",
            metric="subworkflow_completion_ratio",
            unit="ratio",
            default_value=1.0,
        )
        trigger_actuator = Actuator(
            actuator_id=f"{inst_id}_trigger",
            name=f"Sub-Workflow {sub_plan.name} Trigger",
        )
        inst = Instrument(
            instrument_id=inst_id,
            name=f"Composite Sub-Workflow Instrument ({sub_plan.name})",
            sensors={status_sensor.sensor_id: status_sensor},
            actuators={trigger_actuator.actuator_id: trigger_actuator},
        )
        registry.register_instrument(inst)
        return inst_id

    @staticmethod
    def build_composite_experiment_plan(
        experiment_id: str,
        name: str,
        sub_plan: MultiExperimentWorkflowPlan,
        instrument_id: str,
        parameters: Optional[Dict[str, Any]] = None,
    ) -> ExperimentPlan:
        """Create an ExperimentPlan vertex representing a nested MultiExperimentWorkflowPlan."""
        return ExperimentPlan(
            experiment_id=experiment_id,
            name=name,
            control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
            parameters=dict(parameters or {}),
            actions=[
                PlanAction(
                    action_id=f"run_subworkflow_{sub_plan.workflow_id}",
                    name=f"Execute Nested Sub-Workflow: {sub_plan.name}",
                    phase=ExecutionPhase.DURING_EXPERIMENT,
                    target_type=TargetComponentType.INSTRUMENT,
                    target_id=instrument_id,
                    operation="execute_subworkflow",
                    parameters=dict(parameters or {}),
                )
            ],
            metadata={"nested_workflow_plan": sub_plan},
        )


@dataclass
class ConditionalBranchSpec:
    """Defines a runtime conditional branch predicate for an experiment vertex.

    If `should_execute(upstream_artifacts)` returns False, the experiment vertex is
    cleanly bypassed (marked COMPLETED with `{"branch_bypassed": True}`), allowing
    downstream convergence vertices to proceed without failure.
    """

    experiment_id: str
    description: str
    should_execute: Callable[[Dict[str, Any]], bool]
    bypass_artifacts: Dict[str, Any] = field(default_factory=dict)


class DynamicBranchingWorkflowController(MultiExperimentWorkflowController):
    """Extends MultiExperimentWorkflowController with nested sub-workflows & conditional branches."""

    def __init__(
        self,
        registry: HardwareRegistry,
        conditional_branches: Optional[Dict[str, ConditionalBranchSpec]] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(registry=registry, **kwargs)
        self.conditional_branches: Dict[str, ConditionalBranchSpec] = dict(
            conditional_branches or {}
        )
        self.nested_workflow_results: Dict[str, WorkflowExecutionResult] = {}

    def register_conditional_branch(self, spec: ConditionalBranchSpec) -> None:
        self.conditional_branches[spec.experiment_id] = spec

    def _select_controller(self, plan: ExperimentPlan) -> Any:
        base_ctrl = super()._select_controller(plan)
        parent_wf_ctrl = self

        class _HierarchicalExperimentProxy:
            async def execute(
                self,
                exp_plan: ExperimentPlan,
                upstream_context: Optional[Dict[str, Any]] = None,
            ) -> ExperimentExecutionResult:
                up_arts = dict((upstream_context or {}).get("artifacts", {}))

                # 1. Check if a ConditionalBranchSpec governs this experiment vertex
                branch_spec = parent_wf_ctrl.conditional_branches.get(
                    exp_plan.experiment_id
                )
                if branch_spec is not None and not branch_spec.should_execute(up_arts):
                    merged_bypass = {
                        **up_arts,
                        **deepcopy(branch_spec.bypass_artifacts),
                        "branch_bypassed": True,
                    }
                    return ExperimentExecutionResult(
                        experiment_id=exp_plan.experiment_id,
                        name=exp_plan.name,
                        control_strategy=exp_plan.control_strategy,
                        status=ExecutionStatus.COMPLETED,
                        parameters_final=deepcopy(exp_plan.parameters),
                        artifacts=merged_bypass,
                        started_at=utc_now(),
                        completed_at=utc_now(),
                    )

                # 2. Check if this experiment encapsulates a nested MultiExperimentWorkflowPlan
                nested_plan: Optional[MultiExperimentWorkflowPlan] = exp_plan.metadata.get(
                    "nested_workflow_plan"
                )
                if nested_plan is not None:
                    started = utc_now()
                    sub_ctrl = DynamicBranchingWorkflowController(
                        registry=parent_wf_ctrl.registry,
                        human_confirmation_callback=parent_wf_ctrl.human_confirmation_callback,
                        checkpoint_store=parent_wf_ctrl.checkpoint_store,
                        event_bus=parent_wf_ctrl.event_bus,
                    )
                    sub_res = await sub_ctrl.execute_workflow(
                        nested_plan,
                        run_id=f"subwf-{exp_plan.experiment_id}",
                    )
                    parent_wf_ctrl.nested_workflow_results[exp_plan.experiment_id] = sub_res

                    combined_artifacts: Dict[str, Any] = dict(up_arts)
                    combined_telemetry: List[TelemetryPoint] = []
                    combined_actions = []
                    for child_id, child_res in sub_res.experiment_results.items():
                        combined_artifacts.update(deepcopy(child_res.artifacts))
                        combined_artifacts[f"{child_id}_status"] = child_res.status.value
                        combined_telemetry.extend(child_res.telemetry)
                        combined_actions.extend(child_res.action_records)

                    combined_artifacts["subworkflow_id"] = nested_plan.workflow_id
                    combined_artifacts["subworkflow_waves"] = sub_res.execution_waves
                    return ExperimentExecutionResult(
                        experiment_id=exp_plan.experiment_id,
                        name=exp_plan.name,
                        control_strategy=exp_plan.control_strategy,
                        status=sub_res.status,
                        parameters_final=deepcopy(exp_plan.parameters),
                        artifacts=combined_artifacts,
                        telemetry=combined_telemetry,
                        action_records=combined_actions,
                        started_at=started,
                        completed_at=utc_now(),
                        error_message=sub_res.error_message,
                    )

                return await base_ctrl.execute(exp_plan, upstream_context=upstream_context)

        return _HierarchicalExperimentProxy()
