"""Domain models for the INTERSECT Multi-Experiment Workflow strategic pattern."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set


def utc_now() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


class ExecutionPhase(str, Enum):
    """Timing phase relative to an experiment execution."""

    PRE_EXPERIMENT = "PRE_EXPERIMENT"
    DURING_EXPERIMENT = "DURING_EXPERIMENT"
    POST_EXPERIMENT = "POST_EXPERIMENT"


class ControlStrategy(str, Enum):
    """Mutually exclusive primary control strategies for a single experiment.

    Per INTERSECT specification:
    "The Experiment Control and Experiment Steering strategic patterns are
    mutually exclusive for the same experiment, as the Experiment Steering
    strategic pattern extends the Experiment Control strategic pattern."
    """

    EXPERIMENT_CONTROL = "EXPERIMENT_CONTROL"
    EXPERIMENT_STEERING = "EXPERIMENT_STEERING"


class ExecutionStatus(str, Enum):
    """Lifecycle status of an action, experiment, or workflow."""

    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    ABORTED_SAFETY = "ABORTED_SAFETY"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class TargetComponentType(str, Enum):
    """Hardware or virtual subsystem targeted by a plan action."""

    ACTUATOR = "ACTUATOR"
    SENSOR = "SENSOR"
    INSTRUMENT = "INSTRUMENT"
    ROBOT = "ROBOT"
    CONTROLLER = "CONTROLLER"


@dataclass(frozen=True)
class TelemetryPoint:
    """Single measurement or actuator state sample captured during execution."""

    source_id: str
    metric: str
    value: float
    unit: str
    phase: ExecutionPhase
    timestamp: datetime = field(default_factory=utc_now)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PlanAction:
    """A predetermined action inside an ExperimentPlan or MultiExperimentWorkflowPlan."""

    action_id: str
    name: str
    phase: ExecutionPhase
    target_type: TargetComponentType
    target_id: str
    operation: str
    parameters: Dict[str, Any] = field(default_factory=dict)
    requires_human_confirmation: bool = False
    description: str = ""

    def clone_with_parameters(self, updated_params: Dict[str, Any]) -> PlanAction:
        """Return a copy of the action with merged parameters."""
        merged = {**self.parameters, **updated_params}
        return PlanAction(
            action_id=self.action_id,
            name=self.name,
            phase=self.phase,
            target_type=self.target_type,
            target_id=self.target_id,
            operation=self.operation,
            parameters=merged,
            requires_human_confirmation=self.requires_human_confirmation,
            description=self.description,
        )


@dataclass
class ConditionPredicate:
    """Pre- or post-experiment condition check."""

    condition_id: str
    description: str
    phase: ExecutionPhase
    evaluate: Callable[[Dict[str, Any]], bool]
    failure_message: str = "Condition check failed"


@dataclass
class SafetyCondition:
    """Safety condition monitored during an experiment with a predetermined response.

    Per INTERSECT specification:
    "Each experiment controller may monitor the experiment for safety reasons.
    Each experiment plan contains a complete description of the predetermined
    actions to be performed for running its experiment, including any
    safety-related responses."
    """

    safety_id: str
    description: str
    sensor_id: str
    metric: str
    is_safe: Callable[[float], bool]
    response_actions: List[PlanAction] = field(default_factory=list)
    abort_experiment: bool = True


@dataclass
class SteeringRule:
    """Rule for autonomous in-experiment parameter adaptation (Experiment Steering).

    Per INTERSECT specification:
    "If the Experiment Steering strategic pattern is being used for a particular
    experiment, then changing conditions during this experiment are considered in
    performing the predetermined actions while running it."
    """

    rule_id: str
    description: str
    sensor_id: str
    metric: str
    should_steer: Callable[[float, Dict[str, Any]], bool]
    compute_parameter_updates: Callable[[float, Dict[str, Any]], Dict[str, Dict[str, Any]]]
    # Maps target action_id -> parameter dictionary updates


@dataclass
class DesignOfExperimentsPolicy:
    """Post-experiment optimization policy (Design of Experiments strategic pattern).

    Per INTERSECT specification:
    "If the Design of Experiments strategic pattern is being used for a particular
    experiment, then post-experiment conditions are considered in performing the
    predetermined actions to run it with different experiment plan parameters."
    """

    policy_id: str
    description: str
    max_iterations: int
    objective_satisfied: Callable[[Dict[str, Any]], bool]
    propose_next_parameters: Callable[[int, List[Dict[str, Any]], Dict[str, Any]], Dict[str, Any]]


@dataclass
class ExperimentPlan:
    """Predetermined plan for executing an individual experiment."""

    experiment_id: str
    name: str
    control_strategy: ControlStrategy = ControlStrategy.EXPERIMENT_CONTROL
    parameters: Dict[str, Any] = field(default_factory=dict)
    pre_conditions: List[ConditionPredicate] = field(default_factory=list)
    actions: List[PlanAction] = field(default_factory=list)
    safety_conditions: List[SafetyCondition] = field(default_factory=list)
    steering_rules: List[SteeringRule] = field(default_factory=list)
    post_conditions: List[ConditionPredicate] = field(default_factory=list)
    doe_policy: Optional[DesignOfExperimentsPolicy] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate strategic pattern invariants on the ExperimentPlan."""
        if not isinstance(self.control_strategy, ControlStrategy):
            raise ValueError(
                f"Invalid control_strategy '{self.control_strategy}'. Must be ControlStrategy."
            )
        if (
            self.control_strategy == ControlStrategy.EXPERIMENT_CONTROL
            and self.steering_rules
        ):
            raise ValueError(
                f"Experiment '{self.experiment_id}' uses EXPERIMENT_CONTROL and cannot "
                "define in-experiment steering_rules (Experiment Control and Experiment "
                "Steering are mutually exclusive for the same experiment)."
            )
        for cond in self.pre_conditions:
            if cond.phase != ExecutionPhase.PRE_EXPERIMENT:
                raise ValueError(
                    f"Pre-condition '{cond.condition_id}' must have phase PRE_EXPERIMENT."
                )
        for cond in self.post_conditions:
            if cond.phase != ExecutionPhase.POST_EXPERIMENT:
                raise ValueError(
                    f"Post-condition '{cond.condition_id}' must have phase POST_EXPERIMENT."
                )


@dataclass(frozen=True)
class DependencyEdge:
    """Directed edge in the Multi-Experiment Workflow DAG: upstream -> downstream."""

    upstream_id: str
    downstream_id: str
    required_artifacts: Set[str] = field(default_factory=set)
    condition: Optional[Callable[[ExperimentExecutionResult], bool]] = None
    on_dependency_failure_actions: List[PlanAction] = field(default_factory=list)


@dataclass
class MultiExperimentWorkflowPlan:
    """Predetermined plan for orchestrating a DAG of experiments in serial and/or parallel."""

    workflow_id: str
    name: str
    experiments: Dict[str, ExperimentPlan]
    dependencies: List[DependencyEdge] = field(default_factory=list)
    pre_workflow_actions: List[PlanAction] = field(default_factory=list)
    post_workflow_actions: List[PlanAction] = field(default_factory=list)
    pre_conditions: List[ConditionPredicate] = field(default_factory=list)
    post_conditions: List[ConditionPredicate] = field(default_factory=list)
    workflow_doe_policy: Optional[DesignOfExperimentsPolicy] = None


@dataclass
class ActionExecutionRecord:
    """Audit record of a single executed action."""

    action_id: str
    name: str
    phase: ExecutionPhase
    target_id: str
    operation: str
    parameters_used: Dict[str, Any]
    status: ExecutionStatus
    output: Dict[str, Any] = field(default_factory=dict)
    started_at: datetime = field(default_factory=utc_now)
    completed_at: datetime = field(default_factory=utc_now)


@dataclass
class SteeringEventRecord:
    """Audit record when Experiment Steering dynamically adapts action parameters."""

    rule_id: str
    experiment_id: str
    sensor_id: str
    metric: str
    observed_value: float
    updated_actions: Dict[str, Dict[str, Any]]
    timestamp: datetime = field(default_factory=utc_now)


@dataclass
class SafetyEventRecord:
    """Audit record when a SafetyCondition triggers during an experiment."""

    safety_id: str
    experiment_id: str
    sensor_id: str
    metric: str
    observed_value: float
    aborted: bool
    response_records: List[ActionExecutionRecord] = field(default_factory=list)
    timestamp: datetime = field(default_factory=utc_now)


@dataclass
class DoEIterationRecord:
    """Audit record for a single Design of Experiments iteration."""

    iteration: int
    parameters_used: Dict[str, Any]
    metrics_observed: Dict[str, Any]
    objective_satisfied: bool
    proposed_next_parameters: Optional[Dict[str, Any]] = None


@dataclass
class ExperimentExecutionResult:
    """Complete result produced by an ExperimentController (or Steering/DoE extension)."""

    experiment_id: str
    name: str
    control_strategy: ControlStrategy
    status: ExecutionStatus
    parameters_final: Dict[str, Any]
    artifacts: Dict[str, Any] = field(default_factory=dict)
    telemetry: List[TelemetryPoint] = field(default_factory=list)
    action_records: List[ActionExecutionRecord] = field(default_factory=list)
    steering_events: List[SteeringEventRecord] = field(default_factory=list)
    safety_events: List[SafetyEventRecord] = field(default_factory=list)
    doe_iterations: List[DoEIterationRecord] = field(default_factory=list)
    started_at: datetime = field(default_factory=utc_now)
    completed_at: datetime = field(default_factory=utc_now)
    error_message: Optional[str] = None


@dataclass
class WorkflowExecutionResult:
    """Complete result produced by the MultiExperimentWorkflowController."""

    workflow_id: str
    name: str
    status: ExecutionStatus
    execution_waves: List[List[str]]
    experiment_results: Dict[str, ExperimentExecutionResult]
    pre_action_records: List[ActionExecutionRecord] = field(default_factory=list)
    post_action_records: List[ActionExecutionRecord] = field(default_factory=list)
    workflow_doe_iterations: List[DoEIterationRecord] = field(default_factory=list)
    started_at: datetime = field(default_factory=utc_now)
    completed_at: datetime = field(default_factory=utc_now)
    error_message: Optional[str] = None
