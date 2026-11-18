"""Strategic Pattern Controllers: Experiment Control, Experiment Steering, and DoE.

Implements the INTERSECT strategic patterns:
1. ExperimentController: Open-loop automated execution of a predetermined ExperimentPlan
   with a dedicated safety-related feedback loop.
2. ExperimentSteeringController: Extends ExperimentController to autonomously adapt
   predetermined action parameters during execution based on changing conditions.
3. DesignOfExperimentsRunner: Wraps either ExperimentController or
   ExperimentSteeringController to autonomously update experiment plan parameters
   between runs based on post-experiment conditions and results.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Callable, Dict, List, Optional

from .hardware import HardwareRegistry
from .models import (
    ActionExecutionRecord,
    ControlStrategy,
    DoEIterationRecord,
    ExecutionPhase,
    ExecutionStatus,
    ExperimentExecutionResult,
    ExperimentPlan,
    PlanAction,
    SafetyCondition,
    SafetyEventRecord,
    SteeringEventRecord,
    TelemetryPoint,
    utc_now,
)

HumanConfirmationCallback = Callable[[PlanAction, Dict[str, Any]], bool]


class ExperimentController:
    """Executes an ExperimentPlan using the Experiment Control strategic pattern.

    Key characteristics from the INTERSECT specification:
    - Automated execution of a predetermined experiment plan in an open loop control.
    - May involve optional human interaction when explicitly required by an action.
    - Monitors the experiment for safety reasons via a dedicated safety feedback loop
      and executes predetermined safety-related response actions when triggered.
    - Evaluates pre-experiment conditions before running predetermined actions.
    """

    def __init__(
        self,
        registry: HardwareRegistry,
        human_confirmation_callback: Optional[HumanConfirmationCallback] = None,
    ) -> None:
        self.registry = registry
        self.human_confirmation_callback = human_confirmation_callback

    async def execute(
        self,
        plan: ExperimentPlan,
        upstream_context: Optional[Dict[str, Any]] = None,
    ) -> ExperimentExecutionResult:
        """Execute the ExperimentPlan (with optional DoE outer loop if configured)."""
        plan.validate()
        if plan.doe_policy is not None:
            doe_runner = DesignOfExperimentsRunner(self)
            return await doe_runner.execute_with_doe(plan, upstream_context=upstream_context)
        return await self._execute_single_run(plan, upstream_context=upstream_context)

    async def _execute_single_run(
        self,
        plan: ExperimentPlan,
        upstream_context: Optional[Dict[str, Any]] = None,
    ) -> ExperimentExecutionResult:
        started_at = utc_now()
        runtime_params = deepcopy(plan.parameters)
        if upstream_context and "parameter_overrides" in upstream_context:
            runtime_params.update(upstream_context["parameter_overrides"])

        context: Dict[str, Any] = {
            "experiment_id": plan.experiment_id,
            "parameters": runtime_params,
            "upstream": deepcopy(upstream_context or {}),
            "artifacts": {},
            "metrics": {},
        }

        telemetry: List[TelemetryPoint] = []
        action_records: List[ActionExecutionRecord] = []
        steering_events: List[SteeringEventRecord] = []
        safety_events: List[SafetyEventRecord] = []

        # 1. Evaluate Pre-Experiment Conditions
        for pre_cond in plan.pre_conditions:
            if not pre_cond.evaluate(context):
                return ExperimentExecutionResult(
                    experiment_id=plan.experiment_id,
                    name=plan.name,
                    control_strategy=plan.control_strategy,
                    status=ExecutionStatus.FAILED,
                    parameters_final=runtime_params,
                    artifacts=context["artifacts"],
                    telemetry=telemetry,
                    action_records=action_records,
                    steering_events=steering_events,
                    safety_events=safety_events,
                    started_at=started_at,
                    completed_at=utc_now(),
                    error_message=f"Pre-condition '{pre_cond.condition_id}' failed: {pre_cond.failure_message}",
                )

        # Clone actions so steering or parameter bindings do not mutate the blueprint
        working_actions: List[PlanAction] = [
            action.clone_with_parameters(
                {k: v for k, v in runtime_params.items() if k in action.parameters}
            )
            for action in plan.actions
        ]

        # 2. Execute Predetermined Actions across PRE, DURING, and POST phases
        for idx, action in enumerate(working_actions):
            if action.requires_human_confirmation and self.human_confirmation_callback is not None:
                approved = self.human_confirmation_callback(action, context)
                if not approved:
                    return ExperimentExecutionResult(
                        experiment_id=plan.experiment_id,
                        name=plan.name,
                        control_strategy=plan.control_strategy,
                        status=ExecutionStatus.FAILED,
                        parameters_final=runtime_params,
                        artifacts=context["artifacts"],
                        telemetry=telemetry,
                        action_records=action_records,
                        steering_events=steering_events,
                        safety_events=safety_events,
                        started_at=started_at,
                        completed_at=utc_now(),
                        error_message=f"Human operator rejected action '{action.action_id}'.",
                    )

            act_start = utc_now()
            output = await self.registry.dispatch_action(action)
            act_end = utc_now()

            for pt in output.get("telemetry", []):
                telemetry.append(pt)
                context["metrics"][f"{pt.source_id}.{pt.metric}"] = pt.value
                context["metrics"][pt.metric] = pt.value

            if "artifacts" in output:
                context["artifacts"].update(output["artifacts"])
            if "metrics" in output:
                context["metrics"].update(output["metrics"])

            action_records.append(
                ActionExecutionRecord(
                    action_id=action.action_id,
                    name=action.name,
                    phase=action.phase,
                    target_id=action.target_id,
                    operation=action.operation,
                    parameters_used=deepcopy(action.parameters),
                    status=ExecutionStatus.COMPLETED,
                    output={k: v for k, v in output.items() if k != "telemetry"},
                    started_at=act_start,
                    completed_at=act_end,
                )
            )

            # 3. Safety Feedback Loop Check during/around experiment actions
            safety_abort = await self._evaluate_safety_conditions(
                plan=plan,
                telemetry=telemetry,
                safety_events=safety_events,
            )
            if safety_abort:
                return ExperimentExecutionResult(
                    experiment_id=plan.experiment_id,
                    name=plan.name,
                    control_strategy=plan.control_strategy,
                    status=ExecutionStatus.ABORTED_SAFETY,
                    parameters_final=runtime_params,
                    artifacts=context["artifacts"],
                    telemetry=telemetry,
                    action_records=action_records,
                    steering_events=steering_events,
                    safety_events=safety_events,
                    started_at=started_at,
                    completed_at=utc_now(),
                    error_message="Experiment aborted due to safety condition violation.",
                )

            # 4. Hook for Experiment Steering subclasses to adapt remaining actions
            if action.phase == ExecutionPhase.DURING_EXPERIMENT:
                await self._apply_in_experiment_steering(
                    plan=plan,
                    remaining_actions=working_actions[idx + 1 :],
                    runtime_params=runtime_params,
                    context=context,
                    telemetry=telemetry,
                    steering_events=steering_events,
                )

        # 5. Evaluate Post-Experiment Conditions
        for post_cond in plan.post_conditions:
            if not post_cond.evaluate(context):
                return ExperimentExecutionResult(
                    experiment_id=plan.experiment_id,
                    name=plan.name,
                    control_strategy=plan.control_strategy,
                    status=ExecutionStatus.FAILED,
                    parameters_final=runtime_params,
                    artifacts=context["artifacts"],
                    telemetry=telemetry,
                    action_records=action_records,
                    steering_events=steering_events,
                    safety_events=safety_events,
                    started_at=started_at,
                    completed_at=utc_now(),
                    error_message=f"Post-condition '{post_cond.condition_id}' failed: {post_cond.failure_message}",
                )

        context["artifacts"].setdefault("metrics", deepcopy(context["metrics"]))
        return ExperimentExecutionResult(
            experiment_id=plan.experiment_id,
            name=plan.name,
            control_strategy=plan.control_strategy,
            status=ExecutionStatus.COMPLETED,
            parameters_final=runtime_params,
            artifacts=context["artifacts"],
            telemetry=telemetry,
            action_records=action_records,
            steering_events=steering_events,
            safety_events=safety_events,
            started_at=started_at,
            completed_at=utc_now(),
        )

    async def _evaluate_safety_conditions(
        self,
        plan: ExperimentPlan,
        telemetry: List[TelemetryPoint],
        safety_events: List[SafetyEventRecord],
    ) -> bool:
        """Sample monitored safety sensors and execute predetermined safety responses."""
        for safety in plan.safety_conditions:
            if safety.sensor_id not in self.registry.sensors:
                raise KeyError(
                    f"Safety sensor '{safety.sensor_id}' is not registered in HardwareRegistry."
                )
            sensor = self.registry.sensors[safety.sensor_id]
            pt = await sensor.measure(
                phase=ExecutionPhase.DURING_EXPERIMENT,
                metadata={"safety_check": safety.safety_id},
            )
            telemetry.append(pt)

            if not safety.is_safe(pt.value):
                response_records: List[ActionExecutionRecord] = []
                for resp_action in safety.response_actions:
                    r_start = utc_now()
                    r_out = await self.registry.dispatch_action(resp_action)
                    r_end = utc_now()
                    for r_pt in r_out.get("telemetry", []):
                        telemetry.append(r_pt)
                    response_records.append(
                        ActionExecutionRecord(
                            action_id=resp_action.action_id,
                            name=resp_action.name,
                            phase=resp_action.phase,
                            target_id=resp_action.target_id,
                            operation=resp_action.operation,
                            parameters_used=deepcopy(resp_action.parameters),
                            status=ExecutionStatus.COMPLETED,
                            output={k: v for k, v in r_out.items() if k != "telemetry"},
                            started_at=r_start,
                            completed_at=r_end,
                        )
                    )

                safety_events.append(
                    SafetyEventRecord(
                        safety_id=safety.safety_id,
                        experiment_id=plan.experiment_id,
                        sensor_id=safety.sensor_id,
                        metric=safety.metric,
                        observed_value=pt.value,
                        aborted=safety.abort_experiment,
                        response_records=response_records,
                    )
                )
                if safety.abort_experiment:
                    return True
        return False

    async def _apply_in_experiment_steering(
        self,
        plan: ExperimentPlan,
        remaining_actions: List[PlanAction],
        runtime_params: Dict[str, Any],
        context: Dict[str, Any],
        telemetry: List[TelemetryPoint],
        steering_events: List[SteeringEventRecord],
    ) -> None:
        """No-op in base ExperimentController (open-loop execution)."""
        return None


class ExperimentSteeringController(ExperimentController):
    """Autonomous closed-loop controller extending ExperimentController.

    Per INTERSECT specification:
    - "This strategic pattern can be extended using the Experiment Steering
      strategic pattern (instead of the Experiment Control strategic pattern) for
      autonomously executing some or all predetermined experiment plans, with each
      plan's parameters changing autonomously during experiments based on progress."
    - "However, the Experiment Control and Experiment Steering strategic patterns
      are mutually exclusive for the same experiment, as the Experiment Steering
      strategic pattern extends the Experiment Control strategic pattern."
    """

    async def execute(
        self,
        plan: ExperimentPlan,
        upstream_context: Optional[Dict[str, Any]] = None,
    ) -> ExperimentExecutionResult:
        if plan.control_strategy != ControlStrategy.EXPERIMENT_STEERING:
            raise ValueError(
                f"ExperimentSteeringController requires ControlStrategy.EXPERIMENT_STEERING, "
                f"got {plan.control_strategy} on experiment '{plan.experiment_id}'."
            )
        return await super().execute(plan, upstream_context=upstream_context)

    async def _apply_in_experiment_steering(
        self,
        plan: ExperimentPlan,
        remaining_actions: List[PlanAction],
        runtime_params: Dict[str, Any],
        context: Dict[str, Any],
        telemetry: List[TelemetryPoint],
        steering_events: List[SteeringEventRecord],
    ) -> None:
        if not remaining_actions or not plan.steering_rules:
            return

        for rule in plan.steering_rules:
            if rule.sensor_id not in self.registry.sensors:
                raise KeyError(
                    f"Steering sensor '{rule.sensor_id}' not found in HardwareRegistry."
                )
            sensor = self.registry.sensors[rule.sensor_id]
            pt = await sensor.measure(
                phase=ExecutionPhase.DURING_EXPERIMENT,
                metadata={"steering_rule": rule.rule_id},
            )
            telemetry.append(pt)
            context["metrics"][f"{pt.source_id}.{pt.metric}"] = pt.value
            context["metrics"][pt.metric] = pt.value

            if rule.should_steer(pt.value, context):
                updates_by_action = rule.compute_parameter_updates(pt.value, context)
                applied_updates: Dict[str, Dict[str, Any]] = {}

                for rem_action in remaining_actions:
                    if rem_action.action_id in updates_by_action:
                        delta = updates_by_action[rem_action.action_id]
                        rem_action.parameters.update(delta)
                        runtime_params.update(delta)
                        applied_updates[rem_action.action_id] = deepcopy(delta)
                    elif "*" in updates_by_action:
                        delta = updates_by_action["*"]
                        rem_action.parameters.update(delta)
                        runtime_params.update(delta)
                        applied_updates[rem_action.action_id] = deepcopy(delta)

                if applied_updates:
                    steering_events.append(
                        SteeringEventRecord(
                            rule_id=rule.rule_id,
                            experiment_id=plan.experiment_id,
                            sensor_id=rule.sensor_id,
                            metric=rule.metric,
                            observed_value=pt.value,
                            updated_actions=applied_updates,
                        )
                    )


class DesignOfExperimentsRunner:
    """Executes an ExperimentPlan iteratively using the Design of Experiments pattern.

    Per INTERSECT specification:
    - "If the Design of Experiments strategic pattern is being used for a particular
      experiment, then post-experiment conditions are considered in performing the
      predetermined actions to run it with different experiment plan parameters."
    - Can be used in conjunction with either ExperimentController or
      ExperimentSteeringController.
    """

    def __init__(self, controller: ExperimentController) -> None:
        self.controller = controller

    async def execute_with_doe(
        self,
        plan: ExperimentPlan,
        upstream_context: Optional[Dict[str, Any]] = None,
    ) -> ExperimentExecutionResult:
        policy = plan.doe_policy
        if policy is None:
            return await self.controller._execute_single_run(plan, upstream_context=upstream_context)

        if policy.max_iterations < 1:
            raise ValueError("DesignOfExperimentsPolicy.max_iterations must be >= 1.")

        current_params = deepcopy(plan.parameters)
        history: List[Dict[str, Any]] = []
        doe_records: List[DoEIterationRecord] = []
        aggregated_telemetry: List[TelemetryPoint] = []
        aggregated_actions: List[ActionExecutionRecord] = []
        aggregated_steering: List[SteeringEventRecord] = []
        aggregated_safety: List[SafetyEventRecord] = []

        overall_start = utc_now()
        last_result: Optional[ExperimentExecutionResult] = None

        for iteration in range(1, policy.max_iterations + 1):
            iter_plan = ExperimentPlan(
                experiment_id=plan.experiment_id,
                name=plan.name,
                control_strategy=plan.control_strategy,
                parameters=deepcopy(current_params),
                pre_conditions=plan.pre_conditions,
                actions=[deepcopy(a) for a in plan.actions],
                safety_conditions=plan.safety_conditions,
                steering_rules=plan.steering_rules,
                post_conditions=plan.post_conditions,
                doe_policy=None,
                metadata={**plan.metadata, "doe_iteration": iteration},
            )

            last_result = await self.controller._execute_single_run(
                iter_plan, upstream_context=upstream_context
            )
            aggregated_telemetry.extend(last_result.telemetry)
            aggregated_actions.extend(last_result.action_records)
            aggregated_steering.extend(last_result.steering_events)
            aggregated_safety.extend(last_result.safety_events)

            if last_result.status != ExecutionStatus.COMPLETED:
                last_result.doe_iterations = doe_records
                last_result.telemetry = aggregated_telemetry
                last_result.action_records = aggregated_actions
                last_result.steering_events = aggregated_steering
                last_result.safety_events = aggregated_safety
                last_result.started_at = overall_start
                return last_result

            metrics_observed = deepcopy(last_result.artifacts.get("metrics", {}))
            eval_payload = {
                "iteration": iteration,
                "parameters": deepcopy(last_result.parameters_final),
                "metrics": metrics_observed,
                "artifacts": deepcopy(last_result.artifacts),
            }
            history.append(eval_payload)
            satisfied = policy.objective_satisfied(eval_payload)

            next_params: Optional[Dict[str, Any]] = None
            if not satisfied and iteration < policy.max_iterations:
                next_params = policy.propose_next_parameters(
                    iteration, history, deepcopy(current_params)
                )
                current_params.update(next_params)

            doe_records.append(
                DoEIterationRecord(
                    iteration=iteration,
                    parameters_used=deepcopy(last_result.parameters_final),
                    metrics_observed=metrics_observed,
                    objective_satisfied=satisfied,
                    proposed_next_parameters=deepcopy(next_params) if next_params else None,
                )
            )

            if satisfied:
                break

        assert last_result is not None
        last_result.doe_iterations = doe_records
        last_result.telemetry = aggregated_telemetry
        last_result.action_records = aggregated_actions
        last_result.steering_events = aggregated_steering
        last_result.safety_events = aggregated_safety
        last_result.started_at = overall_start
        last_result.completed_at = utc_now()
        return last_result
