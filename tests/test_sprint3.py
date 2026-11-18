"""Sprint 3 Unit and Integration Tests for INTERSECT System-of-Systems & Resilience."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict

from intersect_workflow import (
    Actuator,
    CircuitBreakerOpenError,
    CircuitBreakerState,
    ExecutionPhase,
    ExecutionStatus,
    FacilityNode,
    FederatedSystemOfSystemsRouter,
    HardwareRegistry,
    Instrument,
    IntersectEventBus,
    IntersectWorkflowAPIServer,
    MultiExperimentWorkflowController,
    ObservabilityCollector,
    PlanAction,
    ProvenanceGraphBuilder,
    ResilientHardwareRegistry,
    RetryPolicy,
    Sensor,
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


class TestSprint3SystemOfSystemsAndResilience(unittest.IsolatedAsyncioTestCase):
    """Tests for SoS Federation, Contention Leases, Custody, Retries, CircuitBreakers, PROV-O & Dashboard."""

    async def test_system_of_systems_multi_facility_federation(self) -> None:
        """Verify FederatedSystemOfSystemsRouter bridges capabilities across multiple facilities."""
        full_reg = build_acl_hardware_registry()

        # Split ACL capabilities across two federated facilities:
        # Facility 1: ORNL ACL Wet Chemistry Lab (Synthesis, Robot, GC, HPLC)
        acl_reg = HardwareRegistry()
        acl_reg.register_instrument(full_reg.instruments["synthesis_reactor"])
        acl_reg.register_robot(full_reg.robots["acl_sample_robot"])
        acl_reg.register_instrument(full_reg.instruments["gc_instrument"])
        acl_reg.register_instrument(full_reg.instruments["hplc_instrument"])
        acl_bus = IntersectEventBus(namespace="intersect.acl_lab")

        # Facility 2: ORNL SNS/HFIR X-Ray Beamline Facility (XRM)
        xrm_reg = HardwareRegistry()
        xrm_reg.register_instrument(full_reg.instruments["xrm_instrument"])
        xrm_bus = IntersectEventBus(namespace="intersect.xrm_beamline")

        router = FederatedSystemOfSystemsRouter()
        router.register_facility(
            FacilityNode(
                facility_id="ornl.acl_lab",
                name="Automated Chemical Synthesis Lab",
                site_location="ORNL Bldg 4500N",
                event_bus=acl_bus,
                registry=acl_reg,
            )
        )
        router.register_facility(
            FacilityNode(
                facility_id="ornl.xrm_beamline",
                name="X-Ray Microscopy Beamline Facility",
                site_location="ORNL Bldg 8600",
                event_bus=xrm_bus,
                registry=xrm_reg,
            )
        )

        hub_bus = IntersectEventBus(namespace="intersect.sos_hub")
        router.bridge_telemetry_to_hub(hub_bus)
        fed_registry = router.build_federated_registry(hub_bus)

        self.assertEqual(router.component_to_facility["synthesis_reactor"], "ornl.acl_lab")
        self.assertEqual(router.component_to_facility["xrm_instrument"], "ornl.xrm_beamline")

        controller = MultiExperimentWorkflowController(
            registry=fed_registry,
            event_bus=hub_bus,
        )
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        res = await controller.execute_workflow(plan, run_id="sos-fed-01")
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)

    async def test_resource_contention_leases_and_sample_chain_of_custody(self) -> None:
        """Verify concurrent workflows contend safely via mutex leases and record sample custody."""
        base_reg = build_acl_hardware_registry()
        resilient_reg = ResilientHardwareRegistry(underlying_registry=base_reg)

        controller = MultiExperimentWorkflowController(registry=resilient_reg)
        plan_a = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        plan_b = build_acl_workflow_plan(enable_doe_on_synthesis=False)

        # Execute two workflows concurrently sharing the same hardware registry
        res_a, res_b = await asyncio.gather(
            controller.execute_workflow(plan_a, run_id="concurrent-a"),
            controller.execute_workflow(plan_b, run_id="concurrent-b"),
        )
        self.assertEqual(res_a.status, ExecutionStatus.COMPLETED)
        self.assertEqual(res_b.status, ExecutionStatus.COMPLETED)
        self.assertEqual(len(resilient_reg.scheduler.active_leases()), 0)
        self.assertGreaterEqual(len(resilient_reg.scheduler.lease_history), 20)

        # Verify Sample Chain-of-Custody tracked batch creation, splitting into 3 vials, and archival
        batch_history = resilient_reg.custody_ledger.get_sample_history("ACL-BATCH-2026-01")
        self.assertGreaterEqual(len(batch_history), 2)
        children = resilient_reg.custody_ledger.children_by_parent.get("ACL-BATCH-2026-01", [])
        self.assertIn("VIAL-GC-01", children)
        self.assertIn("VIAL-HPLC-01", children)
        self.assertIn("VIAL-XRM-01", children)

        gc_vial_history = resilient_reg.custody_ledger.get_sample_history("VIAL-GC-01")
        event_types = {e["event_type"] for e in gc_vial_history}
        self.assertIn("CREATED", event_types)
        self.assertIn("SPLIT", event_types)
        self.assertIn("ARCHIVED", event_types)

    async def test_retry_policy_circuit_breaker_and_dead_letter_queue(self) -> None:
        """Verify RetryPolicy recovers from transient faults, CircuitBreaker trips on sustained faults, and DLQ replays."""
        base_reg = build_acl_hardware_registry()
        resilient_reg = ResilientHardwareRegistry(
            underlying_registry=base_reg,
            failure_threshold=2,
            recovery_timeout_s=0.05,
        )

        fallback_recal = PlanAction(
            action_id="gc_recalibrate",
            name="Recalibrate GC Oven before retry",
            phase=ExecutionPhase.DURING_EXPERIMENT,
            target_type=TargetComponentType.ACTUATOR,
            target_id="gc_column_oven",
            operation="recalibrate",
            parameters={"recalibrated": True},
        )
        resilient_reg.set_retry_policy(
            "gc_instrument",
            RetryPolicy(
                max_attempts=3,
                initial_backoff_s=0.005,
                backoff_multiplier=1.5,
                fallback_action=fallback_recal,
            ),
        )

        # 1. Inject 1 transient fault on gc_instrument -> should succeed on attempt 2 after running fallback
        resilient_reg.digital_twin.inject_transient_faults("gc_instrument", fail_next_n_calls=1)
        controller = MultiExperimentWorkflowController(registry=resilient_reg)
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        res = await controller.execute_workflow(plan, run_id="retry-success-run")

        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        self.assertEqual(resilient_reg.total_retries_executed, 1)
        self.assertTrue(base_reg.actuators["gc_column_oven"].state.get("recalibrated"))

        # 2. Inject 5 transient faults -> exceeds failure_threshold=2, trips CircuitBreaker OPEN, pushes to DLQ
        resilient_reg.digital_twin.inject_transient_faults("gc_instrument", fail_next_n_calls=5)
        gc_action = PlanAction(
            action_id="direct_gc_call",
            name="Direct GC Call",
            phase=ExecutionPhase.DURING_EXPERIMENT,
            target_type=TargetComponentType.INSTRUMENT,
            target_id="gc_instrument",
            operation="acquire_chromatogram",
        )
        with self.assertRaises(RuntimeError):
            await resilient_reg.dispatch_action(gc_action)

        cb = resilient_reg.get_circuit_breaker("gc_instrument")
        self.assertEqual(cb.state, CircuitBreakerState.OPEN)
        self.assertEqual(len(resilient_reg.dlq.pending_entries()), 1)

        # Immediate call while OPEN raises CircuitBreakerOpenError
        with self.assertRaises(CircuitBreakerOpenError):
            await resilient_reg.dispatch_action(gc_action)

        # Wait for recovery_timeout_s (0.05s), clear digital twin faults, and replay DLQ
        await asyncio.sleep(0.06)
        resilient_reg.digital_twin.reset_all()
        replayed = await resilient_reg.dlq.replay_all(resilient_reg.dispatch_action)
        self.assertEqual(len(replayed), 2)
        self.assertEqual(cb.state, CircuitBreakerState.CLOSED)
        self.assertEqual(len(resilient_reg.dlq.pending_entries()), 0)

    async def test_w3c_prov_lineage_and_prometheus_observability(self) -> None:
        """Verify ProvenanceGraphBuilder W3C PROV-O output and ObservabilityCollector metrics."""
        reg = build_acl_hardware_registry()
        controller = MultiExperimentWorkflowController(registry=reg)
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=True)
        result = await controller.execute_workflow(plan, run_id="prov-run-01")

        prov_doc = ProvenanceGraphBuilder.build_prov_document(result, run_id="prov-run-01")
        self.assertIn("@context", prov_doc)
        self.assertIn("entity:prov-run-01:synthesis:synthesized_batch_id", prov_doc["entity"])
        self.assertIn("activity:prov-run-01:gas_chromatography", prov_doc["activity"])
        self.assertGreater(len(prov_doc["wasDerivedFrom"]), 3)
        self.assertIn("flowchart TD", prov_doc["mermaid_diagram"])

        obs = ObservabilityCollector()
        trace_id = obs.record_workflow_execution(result, run_id="prov-run-01")
        self.assertTrue(len(trace_id) > 10)
        prom_text = obs.render_prometheus_metrics()
        self.assertIn('intersect_workflows_total{status="COMPLETED"} 1', prom_text)
        self.assertIn("intersect_doe_iterations_total 3", prom_text)

    async def test_dashboard_and_sprint3_api_endpoints(self) -> None:
        """Verify GET /dashboard, /metrics, /provenance, /custody, /resources/leases, and /digital-twin."""
        server = IntersectWorkflowAPIServer(host="127.0.0.1", port=0)
        host, port = await server.start()
        try:
            # 1. GET /dashboard
            code, ctype, html = await _http_request(host, port, "GET", "/dashboard")
            self.assertEqual(code, 200)
            self.assertIn("text/html", ctype)
            self.assertIn("INTERSECT Multi-Experiment Workflow Console", html)

            # 2. POST /digital-twin/inject (inject 1 transient fault on gc_instrument; RetryPolicy will auto-recover!)
            code, _, body = await _http_request(
                host,
                port,
                "POST",
                "/digital-twin/inject",
                {"type": "transient_fault", "target_id": "gc_instrument", "fail_next_n_calls": 1},
            )
            self.assertEqual(code, 200)

            # 3. POST /workflows
            code, _, body = await _http_request(
                host,
                port,
                "POST",
                "/workflows",
                {"use_acl_template": True, "enable_doe": False, "run_id": "sprint3-api-run"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["status"], "COMPLETED")

            # 4. GET /provenance/sprint3-api-run
            code, _, prov_body = await _http_request(
                host, port, "GET", "/provenance/sprint3-api-run"
            )
            self.assertEqual(code, 200)
            prov = json.loads(prov_body)
            self.assertEqual(prov["run_id"], "sprint3-api-run")
            self.assertGreater(len(prov["entity"]), 5)

            # 5. GET /custody/ACL-BATCH-2026-01
            code, _, cust_body = await _http_request(
                host, port, "GET", "/custody/ACL-BATCH-2026-01"
            )
            self.assertEqual(code, 200)
            cust = json.loads(cust_body)
            self.assertIn("VIAL-GC-01", cust["children"])

            # 6. GET /resources/leases
            code, _, leases_body = await _http_request(
                host, port, "GET", "/resources/leases"
            )
            self.assertEqual(code, 200)
            leases = json.loads(leases_body)
            self.assertGreater(leases["history_count"], 10)

            # 7. GET /metrics (Prometheus text format)
            code, ctype, metrics_text = await _http_request(host, port, "GET", "/metrics")
            self.assertEqual(code, 200)
            self.assertIn("text/plain", ctype)
            self.assertIn("intersect_hardware_retries_total 1.0", metrics_text)
        finally:
            await server.stop()


if __name__ == "__main__":
    unittest.main()
