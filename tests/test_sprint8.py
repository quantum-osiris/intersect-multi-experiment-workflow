"""Sprint 8 Unit and Integration Tests for Formal LTL/Petri-Net Verification, 3D Robotics, Co-Kriging & Benchmarks."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict

from intersect_workflow import (
    DeploymentManifestGenerator,
    ExecutionPhase,
    ExecutionStatus,
    IntersectWorkflowAPIServer,
    LabSpatialPathPlanner,
    MultiExperimentWorkflowController,
    MultiFidelityCoKrigingOptimizer,
    ParameterBound,
    PetriNetWorkflowAnalyzer,
    SystemOfSystemsBenchmarkSuite,
    TemporalLogicModelChecker,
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


class TestSprint8Capabilities(unittest.IsolatedAsyncioTestCase):
    """Tests for Formal Verification (LTL/Petri Net), 3D Robotics, Multi-Fidelity Co-Kriging & Cloud-Native."""

    def test_ltl_model_checker_and_petri_net_deadlock_analyzer(self) -> None:
        """Verify LTL safety/liveness proofs and Petri-Net reachability & deadlock freedom."""
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=True)
        ltl_report = TemporalLogicModelChecker.verify_workflow_plan(plan)
        self.assertTrue(ltl_report["all_properties_satisfied"])
        self.assertEqual(ltl_report["properties_checked"], 4)

        # Remove POST_EXPERIMENT cooldown action -> LTL liveness formula must detect counterexample
        faulty_plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        faulty_plan.experiments["synthesis"].actions = [
            a
            for a in faulty_plan.experiments["synthesis"].actions
            if a.phase != ExecutionPhase.POST_EXPERIMENT
        ]
        faulty_ltl = TemporalLogicModelChecker.verify_workflow_plan(faulty_plan)
        self.assertFalse(faulty_ltl["all_properties_satisfied"])

        # Petri-Net reachability & deadlock-freedom analysis
        petri_report = PetriNetWorkflowAnalyzer.analyze(plan)
        self.assertTrue(petri_report.deadlock_free)
        self.assertTrue(petri_report.one_safe_bounded)
        self.assertTrue(petri_report.terminal_marking_reachable)
        self.assertEqual(petri_report.transitions_count, 6)
        self.assertGreater(petri_report.reachable_markings_count, 6)

    def test_3d_spatial_robotics_path_planner_and_inverse_kinematics(self) -> None:
        """Verify 3D A* obstacle-avoiding trajectory and 6-DOF inverse kinematics across stations."""
        planner = LabSpatialPathPlanner(clearance_mm=30.0)
        traj = planner.plan_trajectory(
            from_station="synthesis_reactor",
            to_station="xrm_instrument",
        )
        self.assertTrue(traj.collision_free)
        self.assertGreaterEqual(traj.min_obstacle_clearance_mm, 30.0)
        self.assertGreater(traj.total_distance_mm, 600.0)
        self.assertGreaterEqual(len(traj.waypoints), 3)
        for wp in traj.waypoints:
            self.assertEqual(len(wp.joint_angles_deg), 6)

    async def test_multifidelity_cokriging_transfer_learning_optimizer(self) -> None:
        """Verify Kennedy & O'Hagan Co-Kriging fuses DFT priors with wet-lab observations."""
        mf_opt = MultiFidelityCoKrigingOptimizer(
            bounds=[
                ParameterBound("reaction_temp_c", lower=75.0, upper=95.0, step=10.0),
                ParameterBound("catalyst_mol_pct", lower=1.0, upper=2.0, step=0.5),
            ],
            target_metric="conversion_yield_pct",
            target_threshold=94.0,
        )
        self.assertEqual(len(mf_opt.low_fidelity_samples), 25)

        surf = mf_opt.evaluate_cofidelity_surface(
            high_fidelity_history=[
                {
                    "parameters": {"reaction_temp_c": 75.0, "catalyst_mol_pct": 1.0},
                    "metrics": {"conversion_yield_pct": 83.4},
                }
            ]
        )
        self.assertGreater(surf["learned_scaling_rho"], 0.8)
        self.assertIn("reaction_temp_c", surf["recommended_next_parameters"])

        # Run ACL synthesis with Multi-Fidelity Co-Kriging DoE policy
        registry = build_acl_hardware_registry()
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        plan.experiments["synthesis"].parameters["reaction_temp_c"] = 75.0
        plan.experiments["synthesis"].parameters["catalyst_mol_pct"] = 1.0
        plan.experiments["synthesis"].doe_policy = mf_opt.to_policy(max_iterations=4)

        controller = MultiExperimentWorkflowController(registry=registry)
        res = await controller.execute_workflow(plan, run_id="mf-cokriging-run")
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        self.assertTrue(
            res.experiment_results["synthesis"].doe_iterations[-1].objective_satisfied
        )

    async def test_cloud_native_manifests_benchmarks_and_sprint8_api(self) -> None:
        """Verify K8s CRD/Docker-Compose manifests, SoS benchmark suite, and Sprint 8 HTTP routes."""
        server = IntersectWorkflowAPIServer(host="127.0.0.1", port=0)
        host, port = await server.start()
        try:
            # 1. POST /formal/verify
            code, _, fv_body = await _http_request(
                host, port, "POST", "/formal/verify", {"enable_doe": True}
            )
            self.assertEqual(code, 200)
            fv_data = json.loads(fv_body)
            self.assertTrue(fv_data["ltl_verification"]["all_properties_satisfied"])
            self.assertTrue(fv_data["petri_net_analysis"]["deadlock_free"])

            # 2. POST /robotics/plan-trajectory
            code, _, rb_body = await _http_request(
                host,
                port,
                "POST",
                "/robotics/plan-trajectory",
                {"from_station": "acl_sample_robot", "to_station": "gc_instrument"},
            )
            self.assertEqual(code, 200)
            rb_data = json.loads(rb_body)
            self.assertTrue(rb_data["collision_free"])
            self.assertGreater(rb_data["waypoint_count"], 2)

            # 3. POST /multifidelity/propose
            code, _, mf_body = await _http_request(
                host,
                port,
                "POST",
                "/multifidelity/propose",
                {
                    "high_fidelity_history": [
                        {
                            "parameters": {"reaction_temp_c": 75.0, "catalyst_mol_pct": 1.0},
                            "metrics": {"conversion_yield_pct": 83.4},
                        }
                    ]
                },
            )
            self.assertEqual(code, 200)
            mf_data = json.loads(mf_body)
            self.assertEqual(mf_data["low_fidelity_priors_count"], 25)
            self.assertIn("recommended_next_parameters", mf_data)

            # 4. GET /deployments/manifests
            code, _, dep_body = await _http_request(
                host, port, "GET", "/deployments/manifests"
            )
            self.assertEqual(code, 200)
            dep_data = json.loads(dep_body)
            self.assertEqual(
                dep_data["kubernetes"]["workflow_custom_resource"]["kind"],
                "IntersectWorkflow",
            )
            self.assertIn(
                "capability-synthesis-reactor",
                dep_data["docker_compose"]["services"],
            )

            # 5. POST /benchmarks/run
            code, _, bm_body = await _http_request(
                host, port, "POST", "/benchmarks/run", {"iterations": 2}
            )
            self.assertEqual(code, 200)
            bm_data = json.loads(bm_body)
            self.assertEqual(bm_data["total_workflows_completed"], 2)
            self.assertGreater(bm_data["workflows_per_second"], 1.0)
            self.assertGreater(bm_data["fault_recovery_mttr_ms"], 0.0)
        finally:
            await server.stop()


if __name__ == "__main__":
    unittest.main()
