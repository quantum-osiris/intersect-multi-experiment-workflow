"""Sprint 2 Unit and Integration Tests for INTERSECT Multi-Experiment Workflows."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict, List

from intersect_workflow import (
    ControlStrategy,
    ContinuousSafetyWatchdog,
    DistributedHardwareRegistry,
    ExecutionPhase,
    ExecutionStatus,
    ExperimentPlan,
    HumanInTheLoopGate,
    IntersectEventBus,
    IntersectMessage,
    IntersectWorkflowAPIServer,
    MessageKind,
    MultiExperimentWorkflowController,
    ParameterBound,
    PlanAction,
    ResponseSurfaceDoEOptimizer,
    SafetyCondition,
    TargetComponentType,
    WorkflowBlueprintSerializer,
    WorkflowCheckpointStore,
    build_acl_hardware_registry,
    build_acl_workflow_plan,
)


async def _http_request(
    host: str,
    port: int,
    method: str,
    path: str,
    body: Dict[str, Any] | None = None,
) -> tuple[int, str]:
    """Helper to send an HTTP/1.1 request over asyncio streams."""
    reader, writer = await asyncio.open_connection(host, port)
    try:
        payload_bytes = json.dumps(body).encode("utf-8") if body is not None else b""
        req = (
            f"{method} {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(payload_bytes)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("utf-8") + payload_bytes
        writer.write(req)
        await writer.drain()
        raw_response = await reader.read()
        header_part, _, body_part = raw_response.partition(b"\r\n\r\n")
        status_line = header_part.splitlines()[0].decode("utf-8")
        status_code = int(status_line.split(" ")[1])
        return status_code, body_part.decode("utf-8")
    finally:
        writer.close()
        await writer.wait_closed()


class TestSprint2Capabilities(unittest.IsolatedAsyncioTestCase):
    """Tests for Microservices, Persistence/Resume, Surrogate DoE, Watchdog, HITL, and REST/SSE API."""

    async def test_microservices_event_bus_and_distributed_registry(self) -> None:
        """Verify full ACL workflow executes over IntersectEventBus and CapabilityServiceAdapters."""
        bus = IntersectEventBus(namespace="intersect.acl")
        base_registry = build_acl_hardware_registry()
        dist_registry = DistributedHardwareRegistry(
            bus=bus, underlying_registry=base_registry
        )

        captured_telemetry: List[IntersectMessage] = []
        captured_lifecycle: List[IntersectMessage] = []
        bus.subscribe(
            "intersect.acl.capability.*.*.telemetry",
            lambda msg: self._append_async(captured_telemetry, msg),
        )
        bus.subscribe(
            "intersect.acl.workflow.lifecycle.*",
            lambda msg: self._append_async(captured_lifecycle, msg),
        )

        controller = MultiExperimentWorkflowController(
            registry=dist_registry,
            event_bus=bus,
        )
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        result = await controller.execute_workflow(plan, run_id="bus-run-01")

        self.assertEqual(result.status, ExecutionStatus.COMPLETED)
        self.assertGreater(len(captured_telemetry), 5)
        self.assertGreaterEqual(len(captured_lifecycle), 8)
        command_requests = [
            m for m in bus.message_log if m.kind == MessageKind.COMMAND_REQUEST
        ]
        command_replies = [
            m for m in bus.message_log if m.kind == MessageKind.COMMAND_REPLY
        ]
        self.assertEqual(len(command_requests), len(command_replies))
        self.assertGreaterEqual(len(command_requests), 10)

    @staticmethod
    async def _append_async(target: List[Any], item: Any) -> None:
        target.append(item)

    async def test_declarative_blueprint_serialization_and_execution(self) -> None:
        """Verify declarative JSON blueprint with steering and safety rules loads and runs."""
        blueprint = {
            "workflow_id": "declarative_acl_wf",
            "name": "Declarative Blueprint Workflow",
            "dependencies": [
                {
                    "upstream_id": "synthesis",
                    "downstream_id": "gc_step",
                    "required_artifacts": ["synthesized_batch_id"],
                }
            ],
            "experiments": {
                "synthesis": {
                    "experiment_id": "synthesis",
                    "name": "Declarative Steered Synthesis",
                    "control_strategy": "EXPERIMENT_STEERING",
                    "parameters": {
                        "batch_id": "DECL-BATCH-01",
                        "reaction_temp_c": 85.0,
                        "catalyst_mol_pct": 1.8,
                        "dosing_rate_ml_min": 3.0,
                        "stir_rpm": 400,
                    },
                    "actions": [
                        {
                            "action_id": "dose_step",
                            "name": "Dose Reagents",
                            "phase": "DURING_EXPERIMENT",
                            "target_type": "INSTRUMENT",
                            "target_id": "synthesis_reactor",
                            "operation": "dose",
                            "parameters": {
                                "batch_id": "DECL-BATCH-01",
                                "reaction_temp_c": 85.0,
                                "catalyst_mol_pct": 1.8,
                                "dosing_rate_ml_min": 3.0,
                                "stir_rpm": 400,
                            },
                        },
                        {
                            "action_id": "hold_step",
                            "name": "Hold Reaction",
                            "phase": "DURING_EXPERIMENT",
                            "target_type": "INSTRUMENT",
                            "target_id": "synthesis_reactor",
                            "operation": "hold",
                            "parameters": {
                                "batch_id": "DECL-BATCH-01",
                                "reaction_temp_c": 85.0,
                                "catalyst_mol_pct": 1.8,
                                "dosing_rate_ml_min": 3.0,
                                "stir_rpm": 400,
                            },
                        },
                    ],
                    "steering_rules": [
                        {
                            "rule_id": "temp_high_steer",
                            "description": "Increase stir_rpm when temperature > 90C",
                            "sensor_id": "reactor_temp_sensor",
                            "metric": "temperature_c",
                            "operator": ">",
                            "threshold": 90.0,
                            "parameter_updates": {
                                "hold_step": {"stir_rpm": 750, "dosing_rate_ml_min": 1.4}
                            },
                        }
                    ],
                    "safety_conditions": [
                        {
                            "safety_id": "max_pressure",
                            "sensor_id": "reactor_pressure_sensor",
                            "metric": "pressure_bar",
                            "operator": "<",
                            "threshold": 12.0,
                            "abort_experiment": True,
                            "response_actions": [],
                        }
                    ],
                },
                "gc_step": {
                    "experiment_id": "gc_step",
                    "name": "Declarative GC Step",
                    "control_strategy": "EXPERIMENT_CONTROL",
                    "parameters": {"oven_ramp_c_per_min": 15.0},
                    "actions": [
                        {
                            "action_id": "gc_acq",
                            "name": "Acquire GC",
                            "phase": "DURING_EXPERIMENT",
                            "target_type": "INSTRUMENT",
                            "target_id": "gc_instrument",
                            "operation": "acquire",
                            "parameters": {"oven_ramp_c_per_min": 15.0},
                        }
                    ],
                },
            },
        }

        raw_json = json.dumps(blueprint)
        loaded_plan = WorkflowBlueprintSerializer.from_json(raw_json)
        exported_json = WorkflowBlueprintSerializer.to_json(loaded_plan)
        self.assertIn("declarative_acl_wf", exported_json)

        registry = build_acl_hardware_registry()
        controller = MultiExperimentWorkflowController(registry=registry)
        res = await controller.execute_workflow(loaded_plan)
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        self.assertEqual(
            res.experiment_results["synthesis"].parameters_final["stir_rpm"],
            750,
        )

    async def test_checkpoint_store_and_workflow_resume(self) -> None:
        """Verify checkpointing saves completed upstream vertices and resume skips them."""
        registry = build_acl_hardware_registry()
        store = WorkflowCheckpointStore(":memory:")
        controller = MultiExperimentWorkflowController(
            registry=registry, checkpoint_store=store
        )
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)

        # Force HPLC safety failure on Run 1 by setting column pressure to 450 bar (> 400 bar limit)
        registry.sensors["hplc_column_pressure_sensor"].set_simulated_value(450.0)
        res_failed = await controller.execute_workflow(plan, run_id="resume-run-01")
        self.assertEqual(res_failed.status, ExecutionStatus.ABORTED_SAFETY)
        self.assertEqual(
            res_failed.experiment_results["synthesis"].status,
            ExecutionStatus.COMPLETED,
        )
        self.assertEqual(
            res_failed.experiment_results["sample_splitting"].status,
            ExecutionStatus.COMPLETED,
        )
        self.assertEqual(
            res_failed.experiment_results["hplc_characterization"].status,
            ExecutionStatus.ABORTED_SAFETY,
        )

        # Track how many times synthesis reactor is invoked during resume (should be 0!)
        synth_calls_before = len(registry.sensors["in_situ_ir_sensor"].history)

        # Fix the HPLC column pressure back to normal (185 bar) and resume the workflow
        registry.sensors["hplc_column_pressure_sensor"].set_simulated_value(185.0)
        res_resumed = await controller.resume_workflow("resume-run-01", plan)

        self.assertEqual(res_resumed.status, ExecutionStatus.COMPLETED)
        synth_calls_after = len(registry.sensors["in_situ_ir_sensor"].history)
        self.assertEqual(
            synth_calls_before,
            synth_calls_after,
            "Completed upstream synthesis vertex should be loaded from checkpoint, not re-executed.",
        )
        self.assertEqual(
            res_resumed.experiment_results["quality_consolidation"].status,
            ExecutionStatus.COMPLETED,
        )
        audit_log = store.get_workflow_audit_log("resume-run-01")
        self.assertIsNotNone(audit_log)
        assert audit_log is not None
        self.assertEqual(audit_log["status"], "COMPLETED")
        store.close()

    async def test_response_surface_surrogate_doe_optimizer(self) -> None:
        """Verify ResponseSurfaceDoEOptimizer optimizes multi-parameter synthesis bounds."""
        optimizer = ResponseSurfaceDoEOptimizer(
            bounds=[
                ParameterBound(name="reaction_temp_c", lower=75.0, upper=95.0, step=10.0),
                ParameterBound(name="catalyst_mol_pct", lower=1.0, upper=2.0, step=0.5),
            ],
            target_metric="conversion_yield_pct",
            target_threshold=95.0,
            maximize=True,
        )
        policy = optimizer.to_policy(
            policy_id="surrogate_ucb_doe",
            max_iterations=5,
        )

        registry = build_acl_hardware_registry()
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        plan.experiments["synthesis"].parameters["reaction_temp_c"] = 75.0
        plan.experiments["synthesis"].parameters["catalyst_mol_pct"] = 1.0
        plan.experiments["synthesis"].doe_policy = policy

        controller = MultiExperimentWorkflowController(registry=registry)
        res = await controller.execute_workflow(plan)

        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        synth_res = res.experiment_results["synthesis"]
        self.assertGreaterEqual(len(synth_res.doe_iterations), 2)
        self.assertTrue(synth_res.doe_iterations[-1].objective_satisfied)
        self.assertGreaterEqual(synth_res.artifacts["conversion_yield_pct"], 95.0)

    async def test_continuous_safety_watchdog_and_human_in_the_loop_gate(self) -> None:
        """Verify ContinuousSafetyWatchdog background polling and HumanInTheLoopGate overrides."""
        registry = build_acl_hardware_registry()

        # 1. Test ContinuousSafetyWatchdog
        safety_cond = SafetyCondition(
            safety_id="watchdog_pressure_limit",
            description="Pressure must stay below 10 bar",
            sensor_id="reactor_pressure_sensor",
            metric="pressure_bar",
            is_safe=lambda p: p < 10.0,
            abort_experiment=True,
            response_actions=[
                PlanAction(
                    action_id="wd_shutoff",
                    name="Shutoff heater",
                    phase=ExecutionPhase.DURING_EXPERIMENT,
                    target_type=TargetComponentType.ACTUATOR,
                    target_id="thermal_jacket_heater",
                    operation="emergency_stop",
                )
            ],
        )
        watchdog = ContinuousSafetyWatchdog(
            registry=registry,
            experiment_id="synthesis",
            safety_conditions=[safety_cond],
            poll_interval_s=0.01,
        )
        watchdog.start()
        await asyncio.sleep(0.025)
        self.assertFalse(watchdog.abort_event.is_set())

        # Inject overpressure spike while watchdog is polling in the background
        registry.sensors["reactor_pressure_sensor"].update_context(
            {"simulated_overpressure": 14.2}
        )
        await asyncio.wait_for(watchdog.abort_event.wait(), timeout=1.0)
        await watchdog.stop()
        self.assertEqual(len(watchdog.safety_events), 1)
        self.assertTrue(
            registry.actuators["thermal_jacket_heater"].state.get("emergency_stopped")
        )

        # 2. Test HumanInTheLoopGate parameter override & rejection
        hitl = HumanInTheLoopGate(default_auto_approve=False)
        hitl.register_decision(
            action_id="operator_gated_action",
            approved=True,
            operator_id="dr_smith",
            parameter_overrides={"oven_temp_c": 245.0},
            comment="Approved with elevated column conditioning temperature.",
        )

        exp = ExperimentPlan(
            experiment_id="hitl_exp",
            name="Human Gated Experiment",
            control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
            parameters={"oven_temp_c": 200.0},
            actions=[
                PlanAction(
                    action_id="operator_gated_action",
                    name="Condition GC Column",
                    phase=ExecutionPhase.PRE_EXPERIMENT,
                    target_type=TargetComponentType.ACTUATOR,
                    target_id="gc_column_oven",
                    operation="set_temperature",
                    parameters={"oven_temp_c": 200.0},
                    requires_human_confirmation=True,
                )
            ],
        )
        wf_Controller = MultiExperimentWorkflowController(
            registry=registry,
            human_confirmation_callback=hitl.evaluate_gate,
        )
        exp_res = await wf_Controller._control_controller.execute(exp)
        self.assertEqual(exp_res.status, ExecutionStatus.COMPLETED)
        self.assertEqual(
            exp_res.action_records[0].parameters_used["oven_temp_c"],
            245.0,
        )

    async def test_http_rest_and_sse_telemetry_api_server(self) -> None:
        """Verify REST & SSE API server endpoints over live local TCP sockets."""
        server = IntersectWorkflowAPIServer(host="127.0.0.1", port=0)
        host, port = await server.start()
        try:
            # 1. GET /health
            code, body = await _http_request(host, port, "GET", "/health")
            self.assertEqual(code, 200)
            health = json.loads(body)
            self.assertEqual(health["status"], "healthy")
            self.assertIn("synthesis_reactor", health["capabilities"]["instruments"])

            # 2. POST /approvals/initiate_reagent_dosing
            code, body = await _http_request(
                host,
                port,
                "POST",
                "/approvals/initiate_reagent_dosing",
                {"approved": True, "operator_id": "chief_chemist"},
            )
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(body)["approved"])

            # 3. POST /workflows (Execute full ACL workflow via REST API)
            code, body = await _http_request(
                host,
                port,
                "POST",
                "/workflows",
                {"use_acl_template": True, "enable_doe": True, "run_id": "api-acl-001"},
            )
            self.assertEqual(code, 200)
            wf_audit = json.loads(body)
            self.assertEqual(wf_audit["status"], "COMPLETED")
            self.assertEqual(wf_audit["run_id"], "api-acl-001")

            # 4. GET /workflows/api-acl-001
            code, body = await _http_request(
                host, port, "GET", "/workflows/api-acl-001"
            )
            self.assertEqual(code, 200)
            fetched = json.loads(body)
            self.assertEqual(fetched["workflow_id"], "acl_multi_experiment_workflow")

            # 5. GET /events/stream (SSE telemetry stream)
            code, sse_body = await _http_request(
                host, port, "GET", "/events/stream?limit=10"
            )
            self.assertEqual(code, 200)
            self.assertIn("event: ", sse_body)
            self.assertIn("data: ", sse_body)

            # 6. POST /workflows/emergency-stop
            code, stop_body = await _http_request(
                host,
                port,
                "POST",
                "/workflows/emergency-stop",
                {"reason": "Scheduled safety drill"},
            )
            self.assertEqual(code, 200)
            stop_data = json.loads(stop_body)
            self.assertEqual(stop_data["status"], "ABORTED_SAFETY")
            self.assertIn("thermal_jacket_heater", stop_data["stopped_actuators"])
        finally:
            await server.stop()


if __name__ == "__main__":
    unittest.main()
