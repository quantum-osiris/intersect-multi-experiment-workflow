"""Sprint 6 Unit and Integration Tests for Agent Swarm, Green Chemistry, Protocol Bridges & Time-Travel."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict

from intersect_workflow import (
    CounterfactualScenario,
    CounterfactualWhatIfSimulator,
    ExecutionStatus,
    ExecutionTimeTravelDebugger,
    GreenChemistryAccountant,
    IntersectWorkflowAPIServer,
    LaboratoryInventoryLedger,
    MultiExperimentWorkflowController,
    ProtocolBridgedHardwareRegistry,
    SwarmCoordinator,
    WorkflowVersionRepository,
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


class TestSprint6Capabilities(unittest.IsolatedAsyncioTestCase):
    """Tests for Multi-Agent Swarm, Sustainability/Inventory, EPICS/OPC-UA/SiLA2 Bridges & Time-Travel."""

    def test_multi_agent_scientific_swarm_and_safety_veto_negotiation(self) -> None:
        """Verify SwarmCoordinator resolves Safety Officer veto and Chemist/Spectroscopist critiques."""
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        coordinator = SwarmCoordinator(max_rounds=4)

        # Seed unsafe & sub-optimal initial parameters:
        # T=135C (unsafe exotherm > 106C), catalyst=1.0 (low yield), total_mass_mg=90.0 (< 40mg/vial)
        blackboard, approved = coordinator.negotiate_workflow_parameters(
            plan,
            initial_overrides={
                "synthesis": {
                    "reaction_temp_c": 135.0,
                    "catalyst_mol_pct": 1.0,
                    "dosing_rate_ml_min": 3.0,
                    "stir_rpm": 400,
                },
                "sample_splitting": {"total_mass_mg": 90.0, "num_aliquots": 3},
            },
        )

        self.assertIsNotNone(blackboard.consensus_proposal)
        self.assertEqual(len(blackboard.proposals), 2)
        # Round 1 must have a safety veto
        round1_vetoes = [c for c in blackboard.proposals[0].critiques if c.veto]
        self.assertEqual(len(round1_vetoes), 1)
        # Consensus parameters must satisfy all 3 specialist agents
        self.assertEqual(approved["synthesis"]["reaction_temp_c"], 95.0)
        self.assertEqual(approved["synthesis"]["catalyst_mol_pct"], 2.0)
        self.assertEqual(approved["synthesis"]["stir_rpm"], 700)
        self.assertGreaterEqual(approved["sample_splitting"]["total_mass_mg"], 150.0)

    async def test_consumables_inventory_and_green_chemistry_accountant(self) -> None:
        """Verify E-Factor, PMI, RME %, CO2e footprint, and reagent stock depletion."""
        registry = build_acl_hardware_registry()
        controller = MultiExperimentWorkflowController(registry=registry)
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        result = await controller.execute_workflow(plan, run_id="green-run-01")

        inventory = LaboratoryInventoryLedger()
        initial_precursor = inventory.items["precursor_feedstock_mg"].current_quantity
        accountant = GreenChemistryAccountant(inventory=inventory)
        report = accountant.evaluate_workflow_run(
            result, run_id="green-run-01", deduct_inventory=True
        )

        self.assertGreater(report.isolated_product_mass_mg, 130.0)
        self.assertGreater(report.e_factor, 0.0)
        self.assertGreater(report.process_mass_intensity_pmi, 1.0)
        self.assertGreater(report.reaction_mass_efficiency_pct, 75.0)
        self.assertGreater(report.total_campaign_cost_usd, 0.0)
        self.assertLess(
            inventory.items["precursor_feedstock_mg"].current_quantity,
            initial_precursor,
        )

        # Trigger low-stock alert by consuming nearly all remaining catalyst
        inventory.consume("pd_catalyst_mg", 480.0, reason="stress_test")
        alerts = inventory.low_stock_alerts()
        self.assertTrue(any(a["item_id"] == "pd_catalyst_mg" for a in alerts))

    async def test_epics_opcua_sila2_protocol_bridges(self) -> None:
        """Verify ProtocolBridgedHardwareRegistry translates actions & telemetry into EPICS, OPC-UA & SiLA2."""
        base_reg = build_acl_hardware_registry()
        bridged_reg = ProtocolBridgedHardwareRegistry(base_reg)
        controller = MultiExperimentWorkflowController(registry=bridged_reg)

        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        res = await controller.execute_workflow(plan, run_id="proto-run-01")
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)

        summary = bridged_reg.summary()
        counts = summary["counts_by_protocol"]
        self.assertGreater(counts["EPICS_CA"], 0)
        self.assertGreater(counts["OPC_UA"], 0)
        self.assertGreater(counts["SILA_2"], 0)

        addresses = [f["address"] for f in summary["frames"]]
        self.assertTrue(any(a.startswith("ORNL:SNS:XRM:") for a in addresses))
        self.assertTrue(any(a.startswith("ns=2;s=ACL.Process.") for a in addresses))
        self.assertTrue(any(a.startswith("gov.ornl.intersect.acl/") for a in addresses))

    async def test_blueprint_versioning_time_travel_and_what_if_simulator_api(self) -> None:
        """Verify blueprint git-style diff, time-travel debugger, counterfactual simulator, and Sprint 6 API."""
        repo = WorkflowVersionRepository()
        plan_v1 = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        c1 = repo.commit(plan_v1, author="dr_lee", message="Initial v1 baseline")

        plan_v2 = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        plan_v2.experiments["synthesis"].parameters["reaction_temp_c"] = 98.0
        c2 = repo.commit(plan_v2, author="dr_lee", message="Bump synthesis temp to 98C")

        diff = repo.diff(c1.commit_hash, c2.commit_hash)
        self.assertEqual(
            diff.parameter_changes["synthesis"]["reaction_temp_c"],
            {"before": 95.0, "after": 98.0},
        )

        # Verify Sprint 6 HTTP endpoints on IntersectWorkflowAPIServer
        server = IntersectWorkflowAPIServer(host="127.0.0.1", port=0)
        host, port = await server.start()
        try:
            # 1. POST /swarm/negotiate
            code, _, sw_body = await _http_request(
                host,
                port,
                "POST",
                "/swarm/negotiate",
                {
                    "initial_overrides": {
                        "synthesis": {"reaction_temp_c": 140.0, "catalyst_mol_pct": 1.0}
                    }
                },
            )
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(sw_body)["consensus_reached"])

            # 2. POST /workflows
            code, _, _ = await _http_request(
                host,
                port,
                "POST",
                "/workflows",
                {"use_acl_template": True, "enable_doe": False, "run_id": "sprint6-run"},
            )
            self.assertEqual(code, 200)

            # 3. GET /sustainability/sprint6-run & GET /inventory
            code, _, sust_body = await _http_request(
                host, port, "GET", "/sustainability/sprint6-run"
            )
            self.assertEqual(code, 200)
            sust = json.loads(sust_body)
            self.assertIn("e_factor", sust)
            self.assertIn("sustainability_grade", sust)

            code, _, inv_body = await _http_request(host, port, "GET", "/inventory")
            self.assertEqual(code, 200)
            self.assertGreater(json.loads(inv_body)["depletion_events_count"], 0)

            # 4. GET /protocols/frames
            code, _, proto_body = await _http_request(
                host, port, "GET", "/protocols/frames?limit=30"
            )
            self.assertEqual(code, 200)
            proto_data = json.loads(proto_body)
            self.assertGreater(proto_data["total_frames"], 10)

            # 5. GET /debugger/sprint6-run?step=2
            code, _, dbg_body = await _http_request(
                host, port, "GET", "/debugger/sprint6-run?step=2"
            )
            self.assertEqual(code, 200)
            dbg = json.loads(dbg_body)
            self.assertEqual(dbg["selected_frame"]["step_index"], 2)
            self.assertGreater(dbg["total_steps"], 10)

            # 6. POST /versions/commit & POST /versions/diff
            code, _, v1_body = await _http_request(
                host,
                port,
                "POST",
                "/versions/commit",
                {"author": "pi", "message": "v1", "parameter_overrides": {"synthesis": {"reaction_temp_c": 80.0}}},
            )
            self.assertEqual(code, 200)
            h1 = json.loads(v1_body)["commit_hash"]

            code, _, v2_body = await _http_request(
                host,
                port,
                "POST",
                "/versions/commit",
                {"author": "pi", "message": "v2", "parameter_overrides": {"synthesis": {"reaction_temp_c": 95.0}}},
            )
            self.assertEqual(code, 200)
            h2 = json.loads(v2_body)["commit_hash"]

            code, _, diff_body = await _http_request(
                host,
                port,
                "POST",
                "/versions/diff",
                {"base_commit": h1, "target_commit": h2},
            )
            self.assertEqual(code, 200)
            self.assertEqual(
                json.loads(diff_body)["parameter_changes"]["synthesis"]["reaction_temp_c"]["after"],
                95.0,
            )

            # 7. POST /what-if/simulate
            code, _, wi_body = await _http_request(
                host, port, "POST", "/what-if/simulate", {}
            )
            self.assertEqual(code, 200)
            wi_data = json.loads(wi_body)
            self.assertEqual(wi_data["recommended_scenario_id"], "optimal_95c")
        finally:
            await server.stop()


if __name__ == "__main__":
    unittest.main()
