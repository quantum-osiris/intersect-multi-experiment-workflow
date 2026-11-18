"""Sprint 5 Unit and Integration Tests for Hierarchical Workflows, Diagnostics, Contracts & FAIR RO-Crate."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict

from intersect_workflow import (
    CUSUMDriftDetector,
    CapabilityContractRegistry,
    ConditionalBranchSpec,
    ContractViolationError,
    ControlStrategy,
    DependencyEdge,
    DynamicBranchingWorkflowController,
    ExecutionPhase,
    ExecutionStatus,
    ExperimentPlan,
    IntersectWorkflowAPIServer,
    MultiExperimentWorkflowController,
    MultiExperimentWorkflowPlan,
    OnlineDigitalTwinCalibrator,
    PlanAction,
    ROCrateExporter,
    ReproducibilityVerifier,
    RootCauseDiagnosticsEngine,
    SpecGenerator,
    SubWorkflowCompositeRunner,
    TargetComponentType,
    build_acl_hardware_registry,
    build_acl_workflow_plan,
)


async def _http_request(
    host: str,
    port: int,
    method: str,
    path: str,
    body: Dict[str, Any] | None = None,
) -> tuple[int, str, str]:
    """Send an HTTP/1.1 request over asyncio streams and return (status, content_type, body)."""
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
        header_lines = header_part.decode("utf-8").splitlines()
        status_code = int(header_lines[0].split(" ")[1])
        content_type = ""
        for h in header_lines[1:]:
            if h.lower().startswith("content-type:"):
                content_type = h.split(":", 1)[1].strip()
        return status_code, content_type, body_part.decode("utf-8")
    finally:
        writer.close()
        await writer.wait_closed()


class TestSprint5AdvancedCapabilities(unittest.IsolatedAsyncioTestCase):
    """Tests for Hierarchical Sub-Workflows, Diagnostics/CUSUM, Contracts/Specs & FAIR RO-Crate."""

    async def test_hierarchical_subworkflow_and_dynamic_conditional_branching(self) -> None:
        """Verify nested MultiExperimentWorkflowPlan execution and ConditionalBranchSpec bypass."""
        registry = build_acl_hardware_registry()

        # Build a 2-step child sub-workflow for automated solvent recrystallization & secondary GC
        child_sub_plan = MultiExperimentWorkflowPlan(
            workflow_id="purification_subworkflow",
            name="Automated Recrystallization & Re-Assay Sub-Workflow",
            experiments={
                "recrystallize_step": ExperimentPlan(
                    experiment_id="recrystallize_step",
                    name="Thermal Jacket Recrystallization",
                    control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
                    parameters={"reaction_temp_c": 45.0},
                    actions=[
                        PlanAction(
                            action_id="recryst_cool",
                            name="Cool Jacket for Crystallization",
                            phase=ExecutionPhase.DURING_EXPERIMENT,
                            target_type=TargetComponentType.ACTUATOR,
                            target_id="thermal_jacket_heater",
                            operation="set_temperature",
                            parameters={"reaction_temp_c": 45.0},
                        )
                    ],
                ),
                "secondary_gc_check": ExperimentPlan(
                    experiment_id="secondary_gc_check",
                    name="Secondary GC Verification",
                    control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
                    actions=[
                        PlanAction(
                            action_id="recheck_gc",
                            name="Acquire Secondary GC",
                            phase=ExecutionPhase.DURING_EXPERIMENT,
                            target_type=TargetComponentType.INSTRUMENT,
                            target_id="gc_instrument",
                            operation="acquire_chromatogram",
                        )
                    ],
                ),
            },
            dependencies=[
                DependencyEdge("recrystallize_step", "secondary_gc_check"),
            ],
        )

        inst_id = SubWorkflowCompositeRunner.register_subworkflow_instrument(
            registry, child_sub_plan
        )
        composite_exp = SubWorkflowCompositeRunner.build_composite_experiment_plan(
            experiment_id="optional_purification_composite",
            name="Composite Purification Sub-Workflow Vertex",
            sub_plan=child_sub_plan,
            instrument_id=inst_id,
        )

        # Case A: Execute the nested sub-workflow when volatile_purity_pct < 99.0 (GC is 98.4%)
        parent_plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        parent_plan.experiments["optional_purification_composite"] = composite_exp
        parent_plan.dependencies.append(
            DependencyEdge(
                upstream_id="gas_chromatography",
                downstream_id="optional_purification_composite",
                required_artifacts={"volatile_purity_pct"},
            )
        )
        parent_plan.dependencies.append(
            DependencyEdge(
                upstream_id="optional_purification_composite",
                downstream_id="quality_consolidation",
                required_artifacts={"volatile_purity_pct"},
            )
        )

        branch_active = ConditionalBranchSpec(
            experiment_id="optional_purification_composite",
            description="Run purification if volatile_purity_pct < 99.0%",
            should_execute=lambda arts: float(arts.get("volatile_purity_pct", 100.0)) < 99.0,
        )
        dyn_ctrl = DynamicBranchingWorkflowController(
            registry=registry,
            conditional_branches={"optional_purification_composite": branch_active},
        )
        res_executed = await dyn_ctrl.execute_workflow(parent_plan, run_id="hier-exec-run")
        self.assertEqual(res_executed.status, ExecutionStatus.COMPLETED)
        comp_res = res_executed.experiment_results["optional_purification_composite"]
        self.assertEqual(
            comp_res.artifacts.get("subworkflow_id"),
            "purification_subworkflow",
        )
        self.assertIn("optional_purification_composite", dyn_ctrl.nested_workflow_results)

        # Case B: Bypass the purification sub-workflow when threshold is 95.0% (since 98.4% >= 95.0%)
        branch_bypass = ConditionalBranchSpec(
            experiment_id="optional_purification_composite",
            description="Run purification only if volatile_purity_pct < 95.0%",
            should_execute=lambda arts: float(arts.get("volatile_purity_pct", 100.0)) < 95.0,
        )
        dyn_ctrl_bypass = DynamicBranchingWorkflowController(
            registry=registry,
            conditional_branches={"optional_purification_composite": branch_bypass},
        )
        res_bypassed = await dyn_ctrl_bypass.execute_workflow(
            parent_plan, run_id="hier-bypass-run"
        )
        self.assertEqual(res_bypassed.status, ExecutionStatus.COMPLETED)
        self.assertTrue(
            res_bypassed.experiment_results["optional_purification_composite"].artifacts.get(
                "branch_bypassed"
            )
        )

    async def test_online_digital_twin_calibrator_cusum_and_root_cause_diagnostics(self) -> None:
        """Verify Kalman parameter assimilation, CUSUM drift detection, and fault-tree diagnosis."""
        calibrator = OnlineDigitalTwinCalibrator()
        initial_cov = calibrator.state.error_covariance
        for obs_temp in (92.5, 93.1, 93.4):
            state = calibrator.assimilate_observation(
                setpoint_temp_c=80.0,
                dosing_rate_ml_min=2.5,
                stir_rpm=400.0,
                observed_temp_c=obs_temp,
                observed_yield_pct=95.0,
            )
        self.assertEqual(state.assimilation_steps, 3)
        self.assertLess(state.error_covariance, initial_cov)
        self.assertGreater(state.estimated_exotherm_gain, 8.0)

        # CUSUM sequential drift detection on an upward drifting sensor stream
        detector = CUSUMDriftDetector(slack_k=0.5, threshold_h=3.0)
        series = [25.0, 25.1, 24.9, 25.0, 27.5, 29.0, 31.2]
        alert = detector.analyze_series(
            "reactor_temp_sensor",
            "temperature_c",
            series,
            baseline_mean=25.0,
            baseline_std=0.5,
        )
        self.assertTrue(alert.drift_detected)
        self.assertEqual(alert.direction, "UPWARD")
        self.assertEqual(alert.change_point_index, 4)

        # RootCauseDiagnosticsEngine on a safety-aborted workflow run
        registry = build_acl_hardware_registry()
        registry.sensors["reactor_pressure_sensor"].update_context(
            {"simulated_overpressure": 16.0}
        )
        ctrl = MultiExperimentWorkflowController(registry=registry)
        aborted_res = await ctrl.execute_workflow(
            build_acl_workflow_plan(enable_doe_on_synthesis=False)
        )
        diag_engine = RootCauseDiagnosticsEngine()
        diag = diag_engine.diagnose(aborted_res)
        self.assertEqual(diag.overall_health, "CRITICAL_FAILURE")
        self.assertEqual(diag.root_cause_subsystem, "reactor_pressure_sensor")
        self.assertIn("SAFETY_INTERLOCK_TRIP", diag.fault_category)

    def test_capability_contracts_and_openapi_asyncapi_spec_generation(self) -> None:
        """Verify CapabilityContractRegistry parameter bounds and OpenAPI/AsyncAPI spec output."""
        registry = build_acl_hardware_registry()
        contracts = CapabilityContractRegistry.from_hardware_registry(registry)

        valid_action = PlanAction(
            action_id="valid_dose",
            name="Valid Dosing",
            phase=ExecutionPhase.DURING_EXPERIMENT,
            target_type=TargetComponentType.INSTRUMENT,
            target_id="synthesis_reactor",
            operation="dose",
            parameters={"reaction_temp_c": 95.0, "dosing_rate_ml_min": 2.0, "stir_rpm": 600},
        )
        contracts.validate_action(valid_action)

        invalid_action = PlanAction(
            action_id="overtemp_dose",
            name="Invalid Temperature Setpoint",
            phase=ExecutionPhase.DURING_EXPERIMENT,
            target_type=TargetComponentType.INSTRUMENT,
            target_id="synthesis_reactor",
            operation="dose",
            parameters={"reaction_temp_c": 260.0},  # exceeds maximum=180.0
        )
        with self.assertRaises(ContractViolationError):
            contracts.validate_action(invalid_action)

        openapi_spec = SpecGenerator.generate_openapi_spec(contracts)
        self.assertEqual(openapi_spec["openapi"], "3.1.0")
        self.assertIn("/rocrate/{run_id}", openapi_spec["paths"])
        self.assertIn("synthesis_reactor", openapi_spec["x-intersect-capabilities"])

        asyncapi_spec = SpecGenerator.generate_asyncapi_spec(contracts)
        self.assertEqual(asyncapi_spec["asyncapi"], "2.6.0")
        self.assertIn(
            "intersect.acl.capability.instrument.synthesis_reactor.command",
            asyncapi_spec["channels"],
        )

    async def test_fair_rocrate_reproducibility_and_sprint5_api_endpoints(self) -> None:
        """Verify FAIR RO-Crate 1.1 export, deterministic replay verifier, and Sprint 5 API routes."""
        server = IntersectWorkflowAPIServer(host="127.0.0.1", port=0)
        host, port = await server.start()
        try:
            # 1. GET /openapi.json & GET /asyncapi.json & GET /contracts
            code, _, oa_body = await _http_request(host, port, "GET", "/openapi.json")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(oa_body)["openapi"], "3.1.0")

            code, _, aa_body = await _http_request(host, port, "GET", "/asyncapi.json")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(aa_body)["asyncapi"], "2.6.0")

            code, _, ct_body = await _http_request(host, port, "GET", "/contracts")
            self.assertEqual(code, 200)
            self.assertGreaterEqual(json.loads(ct_body)["count"], 8)

            # 2. POST /workflows to execute a reference ACL run
            code, _, wf_body = await _http_request(
                host,
                port,
                "POST",
                "/workflows",
                {"use_acl_template": True, "enable_doe": True, "run_id": "fair-run-01"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(wf_body)["status"], "COMPLETED")

            # 3. GET /diagnostics/fair-run-01
            code, _, diag_body = await _http_request(
                host, port, "GET", "/diagnostics/fair-run-01"
            )
            self.assertEqual(code, 200)
            diag_data = json.loads(diag_body)
            self.assertIn("twin_calibration", diag_data)
            self.assertGreater(diag_data["twin_calibration"]["assimilation_steps"], 0)

            # 4. GET /rocrate/fair-run-01 (FAIR RO-Crate 1.1 JSON-LD package)
            code, _, crate_body = await _http_request(
                host, port, "GET", "/rocrate/fair-run-01"
            )
            self.assertEqual(code, 200)
            crate = json.loads(crate_body)
            self.assertEqual(crate["@context"], "https://w3id.org/ro/crate/1.1/context")
            root_dataset = next(
                item for item in crate["@graph"] if item["@id"] == "./"
            )
            self.assertEqual(root_dataset["identifier"], "fair-run-01")
            self.assertEqual(len(root_dataset["scientificOutcomeSha256"]), 64)

            # 5. POST /reproducibility/verify (Deterministic replay verification)
            code, _, rep_body = await _http_request(
                host,
                port,
                "POST",
                "/reproducibility/verify",
                {"run_id": "fair-run-01"},
            )
            self.assertEqual(code, 200)
            rep_data = json.loads(rep_body)
            self.assertTrue(rep_data["reproducible"])
            self.assertTrue(rep_data["waves_matched"])
            self.assertTrue(rep_data["digest_matched"])
        finally:
            await server.stop()


if __name__ == "__main__":
    unittest.main()
