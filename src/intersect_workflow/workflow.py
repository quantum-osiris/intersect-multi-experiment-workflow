"""Multi-Experiment Workflow DAG Orchestrator (INTERSECT Strategic Pattern).

Implements:
- WorkflowDAG: Directed Acyclic Graph validation, cycle detection, and topological wave
  decomposition for mixed serial/parallel execution.
- MultiExperimentWorkflowController: Automated open-loop workflow orchestrator that
  monitors experiment controllers for dependency reasons, passes artifacts along edges,
  executes independent experiments in parallel and dependent ones in serial, supports
  workflow-level Design of Experiments, checkpointing/resume, and event bus publishing.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from .controllers import (
    ExperimentController,
    ExperimentSteeringController,
    HumanConfirmationCallback,
)
from .hardware import HardwareRegistry
from .models import (
    ActionExecutionRecord,
    ControlStrategy,
    DependencyEdge,
    DoEIterationRecord,
    ExecutionPhase,
    ExecutionStatus,
    ExperimentExecutionResult,
    ExperimentPlan,
    MultiExperimentWorkflowPlan,
    PlanAction,
    WorkflowExecutionResult,
    utc_now,
)

if TYPE_CHECKING:
    from .microservices import IntersectEventBus
    from .persistence import WorkflowCheckpointStore


class DAGValidationError(ValueError):
    """Raised when the Multi-Experiment Workflow graph is not a valid DAG."""


class WorkflowDAG:
    """Directed Acyclic Graph with experiments as vertices and dependencies as edges."""

    def __init__(
        self,
        experiment_ids: Set[str],
        dependencies: List[DependencyEdge],
    ) -> None:
        self.vertices: Set[str] = set(experiment_ids)
        self.edges: List[DependencyEdge] = list(dependencies)
        self.adj: Dict[str, List[str]] = defaultdict(list)
        self.reverse_adj: Dict[str, List[str]] = defaultdict(list)
        self.edge_map: Dict[Tuple[str, str], DependencyEdge] = {}
        self.in_degree: Dict[str, int] = {v: 0 for v in self.vertices}

        self._build_and_validate()

    def _build_and_validate(self) -> None:
        if not self.vertices:
            raise DAGValidationError("Workflow DAG must contain at least one experiment vertex.")

        for edge in self.edges:
            if edge.upstream_id not in self.vertices:
                raise DAGValidationError(
                    f"Dependency edge references unknown upstream experiment '{edge.upstream_id}'."
                )
            if edge.downstream_id not in self.vertices:
                raise DAGValidationError(
                    f"Dependency edge references unknown downstream experiment '{edge.downstream_id}'."
                )
            if edge.upstream_id == edge.downstream_id:
                raise DAGValidationError(
                    f"Self-dependency detected on experiment '{edge.upstream_id}'."
                )
            key = (edge.upstream_id, edge.downstream_id)
            if key in self.edge_map:
                raise DAGValidationError(
                    f"Duplicate dependency edge '{edge.upstream_id} -> {edge.downstream_id}'."
                )
            self.edge_map[key] = edge
            self.adj[edge.upstream_id].append(edge.downstream_id)
            self.reverse_adj[edge.downstream_id].append(edge.upstream_id)
            self.in_degree[edge.downstream_id] += 1

        # Verify acyclicity using Kahn's algorithm
        self.topological_waves()

    def topological_waves(self) -> List[List[str]]:
        """Decompose the DAG into parallelizable execution waves (Kahn's level-order)."""
        in_deg = dict(self.in_degree)
        ready = deque(sorted(v for v, d in in_deg.items() if d == 0))
        waves: List[List[str]] = []
        visited_count = 0

        while ready:
            current_wave = list(ready)
            ready.clear()
            waves.append(current_wave)
            visited_count += len(current_wave)

            next_wave: List[str] = []
            for u in current_wave:
                for v in sorted(self.adj[u]):
                    in_deg[v] -= 1
                    if in_deg[v] == 0:
                        next_wave.append(v)
            for v in sorted(next_wave):
                ready.append(v)

        if visited_count != len(self.vertices):
            raise DAGValidationError(
                "Cycle detected in Multi-Experiment Workflow graph; orchestration requires a DAG."
            )
        return waves

    def upstream_edges(self, experiment_id: str) -> List[DependencyEdge]:
        """Return all incoming dependency edges for a given experiment vertex."""
        return [
            self.edge_map[(u, experiment_id)]
            for u in self.reverse_adj[experiment_id]
        ]


class MultiExperimentWorkflowController:
    """Orchestrates a MultiExperimentWorkflowPlan across ExperimentControllers.

    Key responsibilities from the INTERSECT specification:
    - Executes a predetermined MultiExperimentWorkflowPlan in an open-loop control.
    - Delegates each experiment vertex to its corresponding ExperimentController
      (or ExperimentSteeringController / DesignOfExperimentsRunner).
    - Monitors experiment controllers for dependency reasons and executes
      dependency-related response actions when needed.
    - Executes independent experiments in parallel and dependent experiments in serial
      according to the workflow DAG.
    - Sprint 2 extensions: Checkpoint persistence, workflow resume, event bus lifecycle
      publishing, and emergency stop interlock.
    """

    def __init__(
        self,
        registry: HardwareRegistry,
        human_confirmation_callback: Optional[HumanConfirmationCallback] = None,
        checkpoint_store: Optional["WorkflowCheckpointStore"] = None,
        event_bus: Optional["IntersectEventBus"] = None,
    ) -> None:
        self.registry = registry
        self.human_confirmation_callback = human_confirmation_callback
        self.checkpoint_store = checkpoint_store
        self.event_bus = event_bus
        self._emergency_stopped = False
        self._control_controller = ExperimentController(
            registry=registry,
            human_confirmation_callback=human_confirmation_callback,
        )
        self._steering_controller = ExperimentSteeringController(
            registry=registry,
            human_confirmation_callback=human_confirmation_callback,
        )

    def _select_controller(self, plan: ExperimentPlan) -> ExperimentController:
        if plan.control_strategy == ControlStrategy.EXPERIMENT_STEERING:
            return self._steering_controller
        return self._control_controller

    async def trigger_emergency_stop(self, reason: str = "Operator Emergency Stop") -> Dict[str, Any]:
        """Immediately halt all registered actuators and mark workflow controller emergency-stopped."""
        self._emergency_stopped = True
        stopped_actuators: List[str] = []
        for act_id, actuator in self.registry.actuators.items():
            await actuator.actuate(
                "emergency_stop",
                {"reason": reason},
                phase=ExecutionPhase.DURING_EXPERIMENT,
            )
            stopped_actuators.append(act_id)

        if self.event_bus is not None:
            from .microservices import IntersectMessage, MessageKind

            await self.event_bus.publish(
                IntersectMessage(
                    topic=f"{self.event_bus.namespace}.workflow.safety.emergency_stop",
                    kind=MessageKind.SAFETY_ALERT,
                    sender_id="workflow_orchestrator",
                    payload={"reason": reason, "stopped_actuators": stopped_actuators},
                )
            )
        return {"status": "ABORTED_SAFETY", "reason": reason, "stopped_actuators": stopped_actuators}

    async def execute_workflow(
        self,
        workflow_plan: MultiExperimentWorkflowPlan,
        run_id: Optional[str] = None,
    ) -> WorkflowExecutionResult:
        """Execute the MultiExperimentWorkflowPlan (with optional workflow-level DoE)."""
        self._emergency_stopped = False
        effective_run_id = run_id or workflow_plan.workflow_id
        if workflow_plan.workflow_doe_policy is not None:
            res = await self._execute_workflow_with_doe(workflow_plan, run_id=effective_run_id)
        else:
            res = await self._execute_single_workflow(workflow_plan, run_id=effective_run_id)

        if self.checkpoint_store is not None:
            self.checkpoint_store.save_workflow_result(effective_run_id, res)
        return res

    async def resume_workflow(
        self,
        run_id: str,
        workflow_plan: MultiExperimentWorkflowPlan,
    ) -> WorkflowExecutionResult:
        """Resume a previously checkpointed workflow run, skipping already COMPLETED experiments."""
        if self.checkpoint_store is None:
            raise ValueError("resume_workflow requires a configured WorkflowCheckpointStore.")
        self._emergency_stopped = False
        completed_map = self.checkpoint_store.load_completed_experiments(run_id)
        res = await self._execute_single_workflow(
            workflow_plan,
            run_id=run_id,
            preloaded_results=completed_map,
        )
        self.checkpoint_store.save_workflow_result(run_id, res)
        return res

    async def _publish_lifecycle_event(
        self,
        event_type: str,
        payload: Dict[str, Any],
    ) -> None:
        if self.event_bus is not None:
            from .microservices import IntersectMessage, MessageKind

            await self.event_bus.publish(
                IntersectMessage(
                    topic=f"{self.event_bus.namespace}.workflow.lifecycle.{event_type}",
                    kind=MessageKind.LIFECYCLE_EVENT,
                    sender_id="workflow_orchestrator",
                    payload=payload,
                )
            )

    async def _execute_single_workflow(
        self,
        workflow_plan: MultiExperimentWorkflowPlan,
        parameter_overrides_by_exp: Optional[Dict[str, Dict[str, Any]]] = None,
        run_id: Optional[str] = None,
        preloaded_results: Optional[Dict[str, ExperimentExecutionResult]] = None,
    ) -> WorkflowExecutionResult:
        started_at = utc_now()
        effective_run_id = run_id or workflow_plan.workflow_id
        dag = WorkflowDAG(
            experiment_ids=set(workflow_plan.experiments.keys()),
            dependencies=workflow_plan.dependencies,
        )
        waves = dag.topological_waves()

        pre_records: List[ActionExecutionRecord] = []
        post_records: List[ActionExecutionRecord] = []
        experiment_results: Dict[str, ExperimentExecutionResult] = {}

        workflow_context: Dict[str, Any] = {
            "workflow_id": workflow_plan.workflow_id,
            "run_id": effective_run_id,
            "experiment_results": experiment_results,
            "artifacts": {},
        }

        await self._publish_lifecycle_event(
            "workflow_started",
            {"workflow_id": workflow_plan.workflow_id, "run_id": effective_run_id, "waves": waves},
        )

        # 1. Check Pre-Workflow Conditions
        for pre_cond in workflow_plan.pre_conditions:
            if not pre_cond.evaluate(workflow_context):
                return WorkflowExecutionResult(
                    workflow_id=workflow_plan.workflow_id,
                    name=workflow_plan.name,
                    status=ExecutionStatus.FAILED,
                    execution_waves=waves,
                    experiment_results=experiment_results,
                    pre_action_records=pre_records,
                    post_action_records=post_records,
                    started_at=started_at,
                    completed_at=utc_now(),
                    error_message=f"Workflow pre-condition '{pre_cond.condition_id}' failed: {pre_cond.failure_message}",
                )

        # 2. Execute Pre-Workflow Actions (only if not resuming with existing results)
        if not preloaded_results:
            for action in workflow_plan.pre_workflow_actions:
                rec = await self._run_workflow_action(action)
                pre_records.append(rec)

        # 3. Event-driven DAG execution
        remaining_deps: Dict[str, int] = dict(dag.in_degree)
        running_tasks: Dict[str, asyncio.Task[ExperimentExecutionResult]] = {}
        failed_or_blocked: Set[str] = set()

        # Seed any preloaded COMPLETED experiments from checkpoint store
        if preloaded_results:
            for exp_id, comp_res in preloaded_results.items():
                if exp_id in workflow_plan.experiments and comp_res.status == ExecutionStatus.COMPLETED:
                    experiment_results[exp_id] = comp_res
                    workflow_context["artifacts"][exp_id] = deepcopy(comp_res.artifacts)
                    for child_id in dag.adj[exp_id]:
                        remaining_deps[child_id] -= 1

        async def _launch_ready_vertices() -> None:
            for exp_id in sorted(workflow_plan.experiments.keys()):
                if (
                    exp_id not in experiment_results
                    and exp_id not in running_tasks
                    and exp_id not in failed_or_blocked
                    and remaining_deps[exp_id] == 0
                ):
                    if self._emergency_stopped:
                        plan = workflow_plan.experiments[exp_id]
                        experiment_results[exp_id] = ExperimentExecutionResult(
                            experiment_id=exp_id,
                            name=plan.name,
                            control_strategy=plan.control_strategy,
                            status=ExecutionStatus.ABORTED_SAFETY,
                            parameters_final=deepcopy(plan.parameters),
                            error_message="Aborted due to workflow emergency stop.",
                        )
                        failed_or_blocked.add(exp_id)
                        for child_id in dag.adj[exp_id]:
                            remaining_deps[child_id] -= 1
                        continue

                    dep_ok, upstream_ctx, err_msg, dep_actions = self._check_upstream_dependencies(
                        exp_id=exp_id,
                        dag=dag,
                        experiment_results=experiment_results,
                    )
                    if not dep_ok:
                        for d_act in dep_actions:
                            rec = await self._run_workflow_action(d_act)
                            post_records.append(rec)
                        plan = workflow_plan.experiments[exp_id]
                        skipped_res = ExperimentExecutionResult(
                            experiment_id=exp_id,
                            name=plan.name,
                            control_strategy=plan.control_strategy,
                            status=ExecutionStatus.SKIPPED,
                            parameters_final=deepcopy(plan.parameters),
                            error_message=err_msg,
                        )
                        experiment_results[exp_id] = skipped_res
                        if self.checkpoint_store is not None:
                            self.checkpoint_store.save_experiment_checkpoint(
                                effective_run_id, skipped_res
                            )
                        failed_or_blocked.add(exp_id)
                        for child_id in dag.adj[exp_id]:
                            remaining_deps[child_id] -= 1
                        continue

                    if parameter_overrides_by_exp and exp_id in parameter_overrides_by_exp:
                        upstream_ctx["parameter_overrides"] = deepcopy(
                            parameter_overrides_by_exp[exp_id]
                        )

                    plan = workflow_plan.experiments[exp_id]
                    controller = self._select_controller(plan)
                    await self._publish_lifecycle_event(
                        "experiment_started",
                        {"run_id": effective_run_id, "experiment_id": exp_id},
                    )
                    running_tasks[exp_id] = asyncio.create_task(
                        controller.execute(plan, upstream_context=upstream_ctx)
                    )

        await _launch_ready_vertices()

        while running_tasks:
            done, _ = await asyncio.wait(
                running_tasks.values(),
                return_when=asyncio.FIRST_COMPLETED,
            )
            completed_ids = [
                exp_id for exp_id, task in running_tasks.items() if task in done
            ]
            for exp_id in completed_ids:
                task = running_tasks.pop(exp_id)
                result = await task
                experiment_results[exp_id] = result
                workflow_context["artifacts"][exp_id] = deepcopy(result.artifacts)
                if self.checkpoint_store is not None:
                    self.checkpoint_store.save_experiment_checkpoint(effective_run_id, result)
                await self._publish_lifecycle_event(
                    "experiment_completed",
                    {
                        "run_id": effective_run_id,
                        "experiment_id": exp_id,
                        "status": result.status.value,
                    },
                )
                for child_id in dag.adj[exp_id]:
                    remaining_deps[child_id] -= 1

            prev_count = -1
            while len(experiment_results) + len(running_tasks) != prev_count:
                prev_count = len(experiment_results) + len(running_tasks)
                await _launch_ready_vertices()

        any_aborted = self._emergency_stopped or any(
            r.status == ExecutionStatus.ABORTED_SAFETY for r in experiment_results.values()
        )
        any_failed_or_skipped = any(
            r.status in (ExecutionStatus.FAILED, ExecutionStatus.SKIPPED)
            for r in experiment_results.values()
        )

        if any_aborted:
            await self._publish_lifecycle_event(
                "workflow_Completed",
                {"run_id": effective_run_id, "status": ExecutionStatus.ABORTED_SAFETY.value},
            )
            return WorkflowExecutionResult(
                workflow_id=workflow_plan.workflow_id,
                name=workflow_plan.name,
                status=ExecutionStatus.ABORTED_SAFETY,
                execution_waves=waves,
                experiment_results=experiment_results,
                pre_action_records=pre_records,
                post_action_records=post_records,
                started_at=started_at,
                completed_at=utc_now(),
                error_message="One or more experiments aborted due to safety conditions.",
            )

        if any_failed_or_skipped:
            await self._publish_lifecycle_event(
                "workflow_completed",
                {"run_id": effective_run_id, "status": ExecutionStatus.FAILED.value},
            )
            return WorkflowExecutionResult(
                workflow_id=workflow_plan.workflow_id,
                name=workflow_plan.name,
                status=ExecutionStatus.FAILED,
                execution_waves=waves,
                experiment_results=experiment_results,
                pre_action_records=pre_records,
                post_action_records=post_records,
                started_at=started_at,
                completed_at=utc_now(),
                error_message="One or more experiments failed or were skipped due to dependencies.",
            )

        # 4. Execute Post-Workflow Actions
        for action in workflow_plan.post_workflow_actions:
            rec = await self._run_workflow_action(action)
            post_records.append(rec)

        # 5. Check Post-Workflow Conditions
        for post_cond in workflow_plan.post_conditions:
            if not post_cond.evaluate(workflow_context):
                return WorkflowExecutionResult(
                    workflow_id=workflow_plan.workflow_id,
                    name=workflow_plan.name,
                    status=ExecutionStatus.FAILED,
                    execution_waves=waves,
                    experiment_results=experiment_results,
                    pre_action_records=pre_records,
                    post_action_records=post_records,
                    started_at=started_at,
                    completed_at=utc_now(),
                    error_message=f"Workflow post-condition '{post_cond.condition_id}' failed: {post_cond.failure_message}",
                )

        await self._publish_lifecycle_event(
            "workflow_completed",
            {"run_id": effective_run_id, "status": ExecutionStatus.COMPLETED.value},
        )
        return WorkflowExecutionResult(
            workflow_id=workflow_plan.workflow_id,
            name=workflow_plan.name,
            status=ExecutionStatus.COMPLETED,
            execution_waves=waves,
            experiment_results=experiment_results,
            pre_action_records=pre_records,
            post_action_records=post_records,
            started_at=started_at,
            completed_at=utc_now(),
        )

    def _check_upstream_dependencies(
        self,
        exp_id: str,
        dag: WorkflowDAG,
        experiment_results: Dict[str, ExperimentExecutionResult],
    ) -> Tuple[bool, Dict[str, Any], Optional[str], List[PlanAction]]:
        """Verify all upstream dependencies succeeded and produced required artifacts."""
        upstream_artifacts: Dict[str, Dict[str, Any]] = {}
        merged_artifacts: Dict[str, Any] = {}

        for edge in dag.upstream_edges(exp_id):
            up_res = experiment_results.get(edge.upstream_id)
            if up_res is None or up_res.status != ExecutionStatus.COMPLETED:
                return (
                    False,
                    {},
                    f"Upstream dependency '{edge.upstream_id}' did not complete (status={getattr(up_res, 'status', None)}).",
                    edge.on_dependency_failure_actions,
                )

            missing = edge.required_artifacts - set(up_res.artifacts.keys())
            if missing:
                return (
                    False,
                    {},
                    f"Upstream dependency '{edge.upstream_id}' missing required artifacts: {sorted(missing)}.",
                    edge.on_dependency_failure_actions,
                )

            if edge.condition is not None and not edge.condition(up_res):
                return (
                    False,
                    {},
                    f"Dependency condition failed on edge '{edge.upstream_id} -> {exp_id}'.",
                    edge.on_dependency_failure_actions,
                )

            upstream_artifacts[edge.upstream_id] = deepcopy(up_res.artifacts)
            merged_artifacts.update(deepcopy(up_res.artifacts))

        return (
            True,
            {
                "by_experiment": upstream_artifacts,
                "artifacts": merged_artifacts,
            },
            None,
            [],
        )

    async def _run_workflow_action(self, action: PlanAction) -> ActionExecutionRecord:
        a_start = utc_now()
        out = await self.registry.dispatch_action(action)
        a_end = utc_now()
        return ActionExecutionRecord(
            action_id=action.action_id,
            name=action.name,
            phase=action.phase,
            target_id=action.target_id,
            operation=action.operation,
            parameters_used=deepcopy(action.parameters),
            status=ExecutionStatus.COMPLETED,
            output={k: v for k, v in out.items() if k != "telemetry"},
            started_at=a_start,
            completed_at=a_end,
        )

    async def _execute_workflow_with_doe(
        self,
        workflow_plan: MultiExperimentWorkflowPlan,
        run_id: Optional[str] = None,
    ) -> WorkflowExecutionResult:
        """Run multi-campaign Design of Experiments across the entire workflow DAG."""
        policy = workflow_plan.workflow_doe_policy
        assert policy is not None

        current_overrides: Dict[str, Dict[str, Any]] = {
            exp_id: deepcopy(exp.parameters)
            for exp_id, exp in workflow_plan.experiments.items()
        }
        history: List[Dict[str, Any]] = []
        doe_records: List[DoEIterationRecord] = []
        overall_start = utc_now()
        last_result: Optional[WorkflowExecutionResult] = None

        for iteration in range(1, policy.max_iterations + 1):
            last_result = await self._execute_single_workflow(
                workflow_plan,
                parameter_overrides_by_exp=current_overrides,
                run_id=f"{run_id or workflow_plan.workflow_id}-iter-{iteration}",
            )
            if last_result.status != ExecutionStatus.COMPLETED:
                last_result.workflow_doe_iterations = doe_records
                last_result.started_at = overall_start
                return last_result

            combined_metrics: Dict[str, Any] = {}
            for exp_id, exp_res in last_result.experiment_results.items():
                combined_metrics[exp_id] = deepcopy(exp_res.artifacts.get("metrics", {}))
                for k, v in exp_res.artifacts.items():
                    if k != "metrics":
                        combined_metrics[f"{exp_id}.{k}"] = deepcopy(v)

            eval_payload = {
                "iteration": iteration,
                "parameters": deepcopy(current_overrides),
                "metrics": combined_metrics,
            }
            history.append(eval_payload)
            satisfied = policy.objective_satisfied(eval_payload)

            next_overrides: Optional[Dict[str, Any]] = None
            if not satisfied and iteration < policy.max_iterations:
                next_overrides = policy.propose_next_parameters(
                    iteration, history, deepcopy(current_overrides)
                )
                for exp_id, delta in next_overrides.items():
                    if isinstance(delta, dict) and exp_id in current_overrides:
                        current_overrides[exp_id].update(delta)

            doe_records.append(
                DoEIterationRecord(
                    iteration=iteration,
                    parameters_used=deepcopy(current_overrides),
                    metrics_observed=combined_metrics,
                    objective_satisfied=satisfied,
                    proposed_next_parameters=deepcopy(next_overrides) if next_overrides else None,
                )
            )
            if satisfied:
                break

        assert last_result is not None
        last_result.workflow_doe_iterations = doe_records
        last_result.started_at = overall_start
        last_result.completed_at = utc_now()
        return last_result
