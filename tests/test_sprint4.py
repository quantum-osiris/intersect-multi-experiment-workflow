"""Sprint 4 Unit and Integration Tests for Security, Pareto/MPC, IRI HPC, and Campaigns."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict

from intersect_workflow import (
    AuthorizationError,
    CampaignItem,
    CampaignQueueScheduler,
    ControlStrategy,
    DataStagingManager,
    DependencyEdge,
    ExecutionPhase,
    ExecutionStatus,
    ExperimentPlan,
    HPCComputeFacility,
    HPCJobSpec,
    IntersectMessage,
    IntersectWorkflowAPIServer,
    MessageKind,
    MessageSigner,
    ModelPredictiveSteeringEngine,
    MultiExperimentWorkflowController,
    MultiObjectiveParetoDoEOptimizer,
    ObjectiveSpec,
    ParameterBound,
    Permission,
    PlanAction,
    Principal,
    RBACAuthorizer,
    Role,
    TamperEvidentAuditChain,
    TargetComponentType,
    WorkflowStaticAnalyzer,
    build_acl_hardware_registry,
    build_acl_workflow_plan,
)


async def _http_request(
    host: str,
    port: int,
    method: str,
    path: str,
    body: Dict[str, Any] | None = None,
    headers: Dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Send an HTTP/1.1 request over asyncio streams and return (status, content_type, body)."""
    reader, writer = await asyncio.open_connection(host, port)
    try:
        payload_bytes = json.dumps(body).encode("utf-8") if body is not None else b""
        extra_hdrs = ""
        for k, v in (headers or {}).items():
            extra_hdrs += f"{k}: {v}\r\n"
        req = (
            f"{method} {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Content-Type: application/json\r\n"
            f"{extra_hdrs}"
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


class TestSprint4EnterpriseCapabilities(unittest.IsolatedAsyncioTestCase):
    """Tests for Zero-Trust Security/Ledger, Pareto DoE & MPC Steering, IRI/HPC, and Campaigns."""

    def test_rbac_hmac_signing_and_tamper_evident_audit_chain(self) -> None:
        """Verify RBAC permissions, HMAC-SHA256 message signing, and SHA-256 hash chain."""
        auth = RBACAuthorizer(enforce_strict=True)
        pi = Principal(
            principal_id="user:dr_oak",
            name="Dr. Oak",
            roles={Role.PRINCIPAL_INVESTIGATOR},
            api_token="tok-pi-123",
        )
        auditor = Principal(
            principal_id="user:auditor_1",
            name="Compliance Auditor",
            roles={Role.AUDITOR},
            api_token="tok-aud-456",
        )
        auth.register_principal(pi)
        auth.register_principal(auditor)

        # PI can execute workflows; Auditor can read audit but cannot execute workflows
        self.assertEqual(
            auth.authorize("tok-pi-123", Permission.EXECUTE_WORKFLOW).principal_id,
            "user:dr_oak",
        )
        self.assertEqual(
            auth.authorize("tok-aud-456", Permission.READ_AUDIT).principal_id,
            "user:auditor_1",
        )
        with self.assertRaises(AuthorizationError):
            auth.authorize("tok-aud-456", Permission.EXECUTE_WORKFLOW)

        # HMAC-SHA256 IntersectMessage signing & tamper detection
        signer = MessageSigner(secret_key="ornl-intersect-secret")
        msg = IntersectMessage(
            topic="intersect.acl.command",
            kind=MessageKind.COMMAND_REQUEST,
            sender_id="orchestrator",
            payload={"operation": "heat", "temp_c": 95.0},
        )
        signed_msg = signer.sign_message(msg)
        self.assertTrue(signer.verify_message(signed_msg))

        tampered_msg = IntersectMessage(
            topic=signed_msg.topic,
            kind=signed_msg.kind,
            sender_id=signed_msg.sender_id,
            payload={"operation": "heat", "temp_c": 250.0},
            message_id=signed_msg.message_id,
            headers=dict(signed_msg.headers),
        )
        self.assertFalse(signer.verify_message(tampered_msg))

        # SHA-256 Tamper-Evident Audit Chain
        chain = TamperEvidentAuditChain()
        chain.append_record("WORKFLOW_STARTED", "user:dr_oak", {"run_id": "r1"})
        chain.append_record("EXPERIMENT_DONE", "user:dr_oak", {"exp": "synthesis", "yield": 97.5})
        ok, err = chain.verify_integrity()
        self.assertTrue(ok)
        self.assertIsNone(err)

        # Mutate block payload in memory -> verify_integrity must detect tampering
        chain.blocks[1].payload["yield"] = 99.9
        ok_after, err_after = chain.verify_integrity()
        self.assertFalse(ok_after)
        self.assertIn("payload_hash tampered", str(err_after))

    async def test_multi_objective_pareto_doe_and_mpc_steering(self) -> None:
        """Verify MultiObjectiveParetoDoEOptimizer and ModelPredictiveSteeringEngine on ACL synthesis."""
        pareto_opt = MultiObjectiveParetoDoEOptimizer(
            bounds=[
                ParameterBound("reaction_temp_c", lower=75.0, upper=95.0, step=10.0),
                ParameterBound("catalyst_mol_pct", lower=1.0, upper=2.0, step=0.5),
            ],
            objectives=[
                ObjectiveSpec(metric="conversion_yield_pct", target_threshold=94.0, maximize=True),
                ObjectiveSpec(metric="pressure_bar", target_threshold=6.0, maximize=False),
            ],
        )

        # Verify Pareto non-dominated sorting directly
        sample_history = [
            {"parameters": {"reaction_temp_c": 75.0}, "metrics": {"conversion_yield_pct": 83.0, "pressure_bar": 3.2}},
            {"parameters": {"reaction_temp_c": 85.0}, "metrics": {"conversion_yield_pct": 89.0, "pressure_bar": 3.7}},
            {"parameters": {"reaction_temp_c": 80.0}, "metrics": {"conversion_yield_pct": 81.0, "pressure_bar": 3.5}},  # dominated by 75.0!
        ]
        front = pareto_opt.compute_pareto_front(sample_history)
        self.assertEqual(len(front), 2)

        # Configure ACL synthesis with MPC lookahead steering + Pareto multi-objective DoE
        mpc_engine = ModelPredictiveSteeringEngine(horizon_steps=3, max_safe_temp_c=96.0)
        registry = build_acl_hardware_registry()
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        synth_plan = plan.experiments["synthesis"]
        synth_plan.parameters["reaction_temp_c"] = 75.0
        synth_plan.parameters["catalyst_mol_pct"] = 1.0
        synth_plan.steering_rules = [mpc_engine.to_steering_rule()]
        synth_plan.doe_policy = pareto_opt.to_policy(max_iterations=5)

        controller = MultiExperimentWorkflowController(registry=registry)
        res = await controller.execute_workflow(plan, run_id="pareto-mpc-run")

        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        synth_res = res.experiment_results["synthesis"]
        self.assertTrue(synth_res.doe_iterations[-1].objective_satisfied)
        self.assertGreaterEqual(synth_res.artifacts["conversion_yield_pct"], 94.0)
        self.assertGreaterEqual(len(synth_res.steering_events), 1)

    async def test_iri_data_staging_and_hpc_co_scheduled_workflow(self) -> None:
        """Verify content-addressable SHA-256 data staging and HPC tomographic reconstruction in a DAG."""
        staging = DataStagingManager()
        hpc = HPCComputeFacility(staging_manager=staging)

        blob = staging.stage_dataset(
            payload={"xrm_projections": 1600, "voxel_um": 0.75},
            source_facility="ornl.xrm_beamline",
            target_facility="ornl.olcf_hpc",
        )
        self.assertTrue(blob.uri.startswith("intersect://staging/ornl.olcf_hpc/sha256/"))
        self.assertTrue(staging.verify_checksum(blob.uri))

        # Co-schedule HPC reconstruction as a vertex inside the ACL Multi-Experiment Workflow DAG
        registry = build_acl_hardware_registry()
        hpc_inst = hpc.build_hpc_instrument("olcf_hpc_cluster")
        registry.register_instrument(hpc_inst)

        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        plan.experiments["hpc_tomography_reconstruction"] = ExperimentPlan(
            experiment_id="hpc_tomography_reconstruction",
            name="OLCF GPU 3D Tomographic Reconstruction",
            control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
            parameters={"nodes": 4, "gpus_per_node": 8, "input_dataset_uri": blob.uri},
            actions=[
                PlanAction(
                    action_id="run_gpu_backprojection",
                    name="Run GPU Filtered Backprojection on OLCF Cluster",
                    phase=ExecutionPhase.DURING_EXPERIMENT,
                    target_type=TargetComponentType.INSTRUMENT,
                    target_id="olcf_hpc_cluster",
                    operation="reconstruct_3d_tomogram",
                    parameters={"nodes": 4, "gpus_per_node": 8, "input_dataset_uri": blob.uri},
                )
            ],
        )
        plan.dependencies.append(
            DependencyEdge(
                upstream_id="xray_microscopy",
                downstream_id="hpc_tomography_reconstruction",
                required_artifacts={"homogeneity_index"},
            )
        )
        plan.dependencies.append(
            DependencyEdge(
                upstream_id="hpc_tomography_reconstruction",
                downstream_id="quality_consolidation",
                required_artifacts={"reconstruction_snr_db"},
            )
        )

        controller = MultiExperimentWorkflowController(registry=registry)
        res = await controller.execute_workflow(plan, run_id="iri-hpc-dag-run")
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        hpc_res = res.experiment_results["hpc_tomography_reconstruction"]
        self.assertEqual(hpc_res.status, ExecutionStatus.COMPLETED)
        self.assertGreater(hpc_res.artifacts["tflops_achieved"], 1000.0)
        self.assertTrue(staging.verify_checksum(hpc_res.artifacts["hpc_output_uri"]))

    async def test_static_analyzer_campaign_scheduler_and_sprint4_api(self) -> None:
        """Verify WorkflowStaticAnalyzer, CampaignQueueScheduler, and Sprint 4 REST endpoints."""
        registry = build_acl_hardware_registry()
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=True)

        # 1. Static analysis report
        report = WorkflowStaticAnalyzer.analyze(plan, registry)
        self.assertTrue(report.valid)
        self.assertGreater(report.parallelism_speedup_factor, 1.0)
        self.assertIn("synthesis", report.safety_monitored_experiments)

        # 2. Live API server verification for /analyze, /campaigns, /iri/stage, /iri/hpc-job, /ledger/verify, and RBAC 403
        authorizer = RBACAuthorizer(enforce_strict=True)
        authorizer.register_principal(
            Principal(
                principal_id="user:pi",
                name="Lead PI",
                roles={Role.PRINCIPAL_INVESTIGATOR},
                api_token="pi-secret-token",
            )
        )
        authorizer.register_principal(
            Principal(
                principal_id="user:auditor",
                name="Read-Only Auditor",
                roles={Role.AUDITOR},
                api_token="auditor-token",
            )
        )

        server = IntersectWorkflowAPIServer(
            host="127.0.0.1",
            port=0,
            authorizer=authorizer,
        )
        host, port = await server.start()
        try:
            pi_hdr = {"X-Intersect-Token": "pi-secret-token"}
            aud_hdr = {"X-Intersect-Token": "auditor-token"}

            # Auditor denied POST /workflows (403 Forbidden)
            code, _, _ = await _http_request(
                host,
                port,
                "POST",
                "/workflows",
                {"use_acl_template": True, "run_id": "denied-run"},
                headers=aud_hdr,
            )
            self.assertEqual(code, 403)

            # POST /analyze allowed for Auditor
            code, _, analyze_body = await _http_request(
                host,
                port,
                "POST",
                "/analyze",
                {"use_acl_template": True, "enable_doe": False},
                headers=aud_hdr,
            )
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(analyze_body)["valid"])

            # POST /campaigns with PI token
            code, _, camp_body = await _http_request(
                host,
                port,
                "POST",
                "/campaigns",
                {
                    "campaign_id": "camp-2026-alpha",
                    "name": "High-Throughput Catalyst Screening Campaign",
                    "runs": [
                        {"run_id": "camp-run-low-prio", "priority": 1, "enable_doe": False},
                        {"run_id": "camp-run-high-prio", "priority": 10, "enable_doe": False},
                    ],
                },
                headers=pi_hdr,
            )
            self.assertEqual(code, 200)
            camp_data = json.loads(camp_body)
            self.assertEqual(camp_data["completed_runs"], 2)
            self.assertTrue(camp_data["ledger_verified"])

            # POST /iri/stage & POST /iri/hpc-job
            code, _, stage_body = await _http_request(
                host,
                port,
                "POST",
                "/iri/stage",
                {"data": {"spectrum": [1.2, 3.4, 5.6]}, "source_facility": "ornl.acl"},
                headers=pi_hdr,
            )
            self.assertEqual(code, 200)
            staged_uri = json.loads(stage_body)["uri"]

            code, _, hpc_body = await _http_request(
                host,
                port,
                "POST",
                "/iri/hpc-job",
                {
                    "job_id": "hpc-dft-01",
                    "application": "dft_catalyst_binding",
                    "nodes": 2,
                    "gpus_per_node": 4,
                    "input_dataset_uri": staged_uri,
                },
                headers=pi_hdr,
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(hpc_body)["status"], "COMPLETED")

            # GET /ledger/verify
            code, _, ledger_body = await _http_request(
                host, port, "GET", "/ledger/verify", headers=aud_hdr
            )
            self.assertEqual(code, 200)
            ledger_data = json.loads(ledger_body)
            self.assertTrue(ledger_data["verified"])
            self.assertGreaterEqual(ledger_data["block_count"], 4)
        finally:
            await server.stop()


if __name__ == "__main__":
    unittest.main()
