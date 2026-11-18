"""Unit and integration tests for the INTERSECT Multi-Experiment Workflow package."""

from __future__ import annotations

import asyncio
import unittest

from intersect_workflow import (
    Actuator,
    ConditionPredicate,
    ControlStrategy,
    DAGValidationError,
    DependencyEdge,
    DesignOfExperimentsPolicy,
    ExecutionPhase,
    ExecutionStatus,
    ExperimentController,
    ExperimentPlan,
    ExperimentSteeringController,
    HardwareRegistry,
    Instrument,
    MultiExperimentWorkflowController,
    MultiExperimentWorkflowPlan,
    PlanAction,
    Robot,
    SafetyCondition,
    Sensor,
    SteeringRule,
    TargetComponentType,
    WorkflowDAG,
    build_acl_hardware_registry,
    build_acl_workflow_plan,
)


class TestIntersectMultiExperimentWorkflow(unittest.IsolatedAsyncioTestCase):
    """Comprehensive verification of the INTERSECT Multi-Experiment Workflow pattern."""

    def test_hardware_subsystem_invariants(self) -> None:
        """Instrument must contain >=1 Sensor; Robot must contain >=1 Actuator."""
        with self.assertRaises(ValueError):
            Instrument(instrument_id="bad_inst", name="No Sensors", sensors={})

        with self.assertRaises(ValueError):
            Robot(robot_id="bad_robot", name="No Actuators", actuators={})

    def test_control_and_steering_mutual_exclusivity(self) -> None:
        """Experiment Control and Experiment Steering are mutually exclusive on one experiment."""
        rule = SteeringRule(
            rule_id="r1",
            description="steer",
            sensor_id="s1",
            metric="m1",
            should_steer=lambda val, ctx: True,
            compute_parameter_updates=lambda val, ctx: {},
        )
        with self.assertRaises(ValueError):
            ExperimentPlan(
                experiment_id="exp_invalid",
                name="Invalid Mixed Control + Steering",
                control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
                steering_rules=[rule],
            )

    def test_dag_validation_and_topological_waves(self) -> None:
        """WorkflowDAG computes waves and rejects cycles or invalid edges."""
        dag = WorkflowDAG(
            experiment_ids={"A", "B", "C", "D"},
            dependencies=[
                DependencyEdge("A", "B"),
                DependencyEdge("A", "C"),
                DependencyEdge("B", "D"),
                DependencyEdge("C", "D"),
            ],
        )
        self.assertEqual(dag.topological_waves(), [["A"], ["B", "C"], ["D"]])

        # Cycle detection: A -> B -> C -> A
        with self.assertRaises(DAGValidationError):
            WorkflowDAG(
                experiment_ids={"A", "B", "C"},
                dependencies=[
                    DependencyEdge("A", "B"),
                    DependencyEdge("B", "C"),
                    DependencyEdge("C", "A"),
                ],
            )

    async def test_safety_feedback_loop_aborts_and_runs_response_actions(self) -> None:
        """Safety interlock triggers emergency actuator shutoff and aborts experiment."""
        registry = build_acl_hardware_registry()
        # Simulate dangerous overpressure (> 12.0 bar) in the synthesis reactor
        registry.sensors["reactor_pressure_sensor"].update_context(
            {"simulated_overpressure": 15.5}
        )

        workflow_plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        controller = MultiExperimentWorkflowController(registry=registry)
        result = await controller.execute_workflow(workflow_plan)

        self.assertEqual(result.status, ExecutionStatus.ABORTED_SAFETY)
        synth_res = result.experiment_results["synthesis"]
        self.assertEqual(synth_res.status, ExecutionStatus.ABORTED_SAFETY)
        self.assertEqual(len(synth_res.safety_events), 1)
        self.assertEqual(synth_res.safety_events[0].observed_value, 15.5)
        self.assertEqual(len(synth_res.safety_events[0].response_records), 2)
        self.assertTrue(
            registry.actuators["thermal_jacket_heater"].state.get("emergency_stopped")
        )
        # Downstream experiments should be skipped when upstream synthesis aborts
        self.assertEqual(
            result.experiment_results["sample_splitting"].status,
            ExecutionStatus.SKIPPED,
        )

    async def test_acl_science_use_case_end_to_end_with_steering_and_doe(self) -> None:
        """Verify full ACL workflow: Synthesis (Steering + DoE) -> Split -> Parallel (GC, HPLC, XRM) -> Consolidation."""
        registry = build_acl_hardware_registry()
        workflow_plan = build_acl_workflow_plan(enable_doe_on_synthesis=True)
        controller = MultiExperimentWorkflowController(registry=registry)

        result = await controller.execute_workflow(workflow_plan)

        self.assertEqual(result.status, ExecutionStatus.COMPLETED)
        self.assertEqual(
            result.execution_waves,
            [
                ["synthesis"],
                ["sample_splitting"],
                ["gas_chromatography", "hplc_characterization", "xray_microscopy"],
                ["quality_consolidation"],
            ],
        )

        # Verify Synthesis ran DoE across 3 iterations to reach >= 94% conversion yield
        synth_res = result.experiment_results["synthesis"]
        self.assertEqual(synth_res.status, ExecutionStatus.COMPLETED)
        self.assertEqual(len(synth_res.doe_iterations), 3)
        self.assertFalse(synth_res.doe_iterations[0].objective_satisfied)
        self.assertFalse(synth_res.doe_iterations[1].objective_satisfied)
        self.assertTrue(synth_res.doe_iterations[2].objective_satisfied)
        self.assertGreaterEqual(synth_res.artifacts["conversion_yield_pct"], 94.0)

        # Verify Experiment Steering fired during synthesis to mitigate exotherm
        self.assertGreaterEqual(len(synth_res.steering_events), 1)
        self.assertEqual(synth_res.parameters_final["stir_rpm"], 700)
        self.assertEqual(synth_res.parameters_final["dosing_rate_ml_min"], 1.5)

        # Verify parallel characterization experiments all completed
        for char_id in ("gas_chromatography", "hplc_characterization", "xray_microscopy"):
            self.assertEqual(
                result.experiment_results[char_id].status,
                ExecutionStatus.COMPLETED,
            )

        # Verify serial convergence experiment completed after receiving all 3 characterization artifacts
        self.assertEqual(
            result.experiment_results["quality_consolidation"].status,
            ExecutionStatus.COMPLETED,
        )

    async def test_workflow_level_doe_across_campaigns(self) -> None:
        """Verify workflow-level Design of Experiments updates parameters across full DAG runs."""
        registry = HardwareRegistry()
        heater = Actuator("heater_1", "Heater")
        sensor = Sensor(
            "yield_sensor",
            "Yield Sensor",
            metric="yield_pct",
            unit="%",
            read_fn=lambda ctx: float(ctx.get("temp_c", 50.0)) * 1.1,
        )
        inst = Instrument(
            "mini_reactor",
            "Mini Reactor",
            sensors={"yield_sensor": sensor},
            actuators={"heater_1": heater},
        )
        registry.register_instrument(inst)

        exp_plan = ExperimentPlan(
            experiment_id="exp_a",
            name="Single Reactor Step",
            control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
            parameters={"temp_c": 60.0},
            actions=[
                PlanAction(
                    action_id="run_step",
                    name="Run Reactor",
                    phase=ExecutionPhase.DURING_EXPERIMENT,
                    target_type=TargetComponentType.INSTRUMENT,
                    target_id="mini_reactor",
                    operation="react",
                    parameters={"temp_c": 60.0},
                )
            ],
        )

        wf_plan = MultiExperimentWorkflowPlan(
            workflow_id="wf_doe_test",
            name="Workflow DoE Campaign",
            experiments={"exp_a": exp_plan},
            workflow_doe_policy=DesignOfExperimentsPolicy(
                policy_id="wf_doe",
                description="Increase temp_c by 15C per campaign until yield_pct >= 90.",
                max_iterations=4,
                objective_satisfied=lambda payload: float(
                    payload["metrics"].get("exp_a", {}).get("yield_pct", 0.0)
                )
                >= 90.0,
                propose_next_parameters=lambda it, hist, cur: {
                    "exp_a": {"temp_c": float(cur["exp_a"]["temp_c"]) + 15.0}
                },
            ),
        )

        controller = MultiExperimentWorkflowController(registry=registry)
        res = await controller.execute_workflow(wf_plan)

        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        self.assertEqual(len(res.workflow_doe_iterations), 3)
        self.assertTrue(res.workflow_doe_iterations[-1].objective_satisfied)
        self.assertEqual(
            res.experiment_results["exp_a"].parameters_final["temp_c"],
            90.0,
        )


if __name__ == "__main__":
    unittest.main()
