"""Sprint 7 Unit and Integration Tests for Intent Compiler, GP Active Learning, Stream QoS & Manuscript Generator."""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict

from intersect_workflow import (
    AcquisitionStrategy,
    AdaptiveTelemetryStreamProcessor,
    ExecutionStatus,
    GaussianProcessActiveLearner,
    IntentWorkflowCompiler,
    IntersectWorkflowAPIServer,
    MultiExperimentWorkflowController,
    ParameterBound,
    QoSPriority,
    ScientificPublicationGenerator,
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


class TestSprint7Capabilities(unittest.IsolatedAsyncioTestCase):
    """Tests for Intent Compiler, Bayesian GP Active Learning, Stream Compression/QoS & Manuscripts."""

    async def test_scientific_intent_and_dsl_workflow_compiler(self) -> None:
        """Verify DSL and natural-language scientific intent statements compile and execute."""
        dsl = (
            "SYNTHESIZE(temp=95, catalyst=2.0, steer=True, doe_target=94.0) "
            "-> SPLIT(aliquots=3) -> PARALLEL[GC, HPLC, XRM] -> CONSOLIDATE(min_purity=95.0)"
        )
        compiled_dsl = IntentWorkflowCompiler.compile(dsl, workflow_id="dsl_acl_wf")
        self.assertEqual(
            compiled_dsl.execution_waves,
            [
                ["synthesis"],
                ["sample_splitting"],
                ["gas_chromatography", "hplc_characterization", "xray_microscopy"],
                ["quality_consolidation"],
            ],
        )
        self.assertIn(
            "synthesis:reactor_overpressure_interlock",
            compiled_dsl.auto_bound_safety_interlocks,
        )

        # Compile a subset natural-language intent (only GC + HPLC characterization)
        nl_intent = (
            "Synthesize batch at 95C with catalyst 2.0 mol% using exotherm steering, "
            "split into 2 aliquots, run parallel GC and HPLC characterization, then consolidate"
        )
        compiled_nl = IntentWorkflowCompiler.compile(nl_intent, workflow_id="nl_subset_wf")
        self.assertEqual(
            compiled_nl.execution_waves,
            [
                ["synthesis"],
                ["sample_splitting"],
                ["gas_chromatography", "hplc_characterization"],
                ["quality_consolidation"],
            ],
        )

        registry = build_acl_hardware_registry()
        controller = MultiExperimentWorkflowController(registry=registry)
        res = await controller.execute_workflow(compiled_nl.workflow_plan)
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)

    async def test_bayesian_gaussian_process_active_learning(self) -> None:
        """Verify exact GP posterior variance reduction and Expected Improvement DoE execution."""
        bounds = [
            ParameterBound("reaction_temp_c", lower=75.0, upper=95.0, step=10.0),
            ParameterBound("catalyst_mol_pct", lower=1.0, upper=2.0, step=0.5),
        ]
        learner = GaussianProcessActiveLearner(
            bounds=bounds,
            target_metric="conversion_yield_pct",
            target_threshold=94.0,
            acquisition=AcquisitionStrategy.EXPECTED_IMPROVEMENT,
        )

        hist_1 = [
            {
                "parameters": {"reaction_temp_c": 75.0, "catalyst_mol_pct": 1.0},
                "metrics": {"conversion_yield_pct": 83.4},
            }
        ]
        surf_1 = learner.evaluate_posterior_surface(hist_1)

        hist_3 = hist_1 + [
            {
                "parameters": {"reaction_temp_c": 85.0, "catalyst_mol_pct": 1.5},
                "metrics": {"conversion_yield_pct": 89.8},
            },
            {
                "parameters": {"reaction_temp_c": 95.0, "catalyst_mol_pct": 1.0},
                "metrics": {"conversion_yield_pct": 86.2},
            },
        ]
        surf_3 = learner.evaluate_posterior_surface(hist_3)

        # Verify that assimilating additional samples strictly reduces GP posterior uncertainty
        self.assertLess(surf_3["mean_posterior_std"], surf_1["mean_posterior_std"])
        self.assertIn("reaction_temp_c", surf_3["recommended_next_parameters"])

        # Run ACL workflow with GP Active Learner policy on synthesis
        registry = build_acl_hardware_registry()
        plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
        plan.experiments["synthesis"].parameters["reaction_temp_c"] = 75.0
        plan.experiments["synthesis"].parameters["catalyst_mol_pct"] = 1.0
        plan.experiments["synthesis"].doe_policy = learner.to_policy(max_iterations=5)

        controller = MultiExperimentWorkflowController(registry=registry)
        res = await controller.execute_workflow(plan, run_id="gp-al-run")
        self.assertEqual(res.status, ExecutionStatus.COMPLETED)
        self.assertTrue(
            res.experiment_results["synthesis"].doe_iterations[-1].objective_satisfied
        )

    def test_streaming_telemetry_deadband_compression_and_qos_backpressure(self) -> None:
        """Verify deadband filtering, sliding-window p95 stats, and zero-drop QoS safety priority."""
        proc = AdaptiveTelemetryStreamProcessor(
            default_deadband=0.5,
            window_size=50,
            max_tokens=3,
        )

        # 1. Ingest 5 samples where 3 are within the 0.5C deadband of 25.0C
        self.assertTrue(proc.ingest_sample("s1", "temp_c", 25.0))
        self.assertFalse(proc.ingest_sample("s1", "temp_c", 25.1))  # suppressed by deadband
        self.assertFalse(proc.ingest_sample("s1", "temp_c", 25.2))  # suppressed by deadband
        self.assertTrue(proc.ingest_sample("s1", "temp_c", 26.0))
        self.assertTrue(proc.ingest_sample("s1", "temp_c", 27.5))

        self.assertEqual(proc.deadband_suppressed_samples, 2)
        self.assertEqual(proc.available_tokens, 0)

        # 2. Token bucket is now exhausted (0 tokens): NORMAL_TELEMETRY drops, CRITICAL_SAFETY passes!
        self.assertFalse(
            proc.ingest_sample("s1", "temp_c", 30.0, qos=QoSPriority.NORMAL_TELEMETRY)
        )
        self.assertTrue(
            proc.ingest_sample(
                "s1", "overpressure_alert", 15.5, qos=QoSPriority.CRITICAL_SAFETY
            )
        )
        self.assertEqual(proc.dropped_by_qos[QoSPriority.NORMAL_TELEMETRY.value], 1)
        self.assertEqual(proc.dropped_by_qos[QoSPriority.CRITICAL_SAFETY.value], 0)
        self.assertEqual(proc.transmitted_by_qos[QoSPriority.CRITICAL_SAFETY.value], 1)

        stats = proc.compute_window_stats("s1.temp_c")
        self.assertIsNotNone(stats)
        assert stats is not None
        self.assertEqual(stats.count, 6)
        self.assertEqual(stats.min_val, 25.0)
        self.assertEqual(stats.max_val, 30.0)

    async def test_scientific_manuscript_generator_and_sprint7_api(self) -> None:
        """Verify Markdown/LaTeX manuscript generation and Sprint 7 HTTP endpoints."""
        server = IntersectWorkflowAPIServer(host="127.0.0.1", port=0)
        host, port = await server.start()
        try:
            # 1. POST /intent/compile with execute=True
            code, _, comp_body = await _http_request(
                host,
                port,
                "POST",
                "/intent/compile",
                {
                    "intent": "Synthesize batch at 95C with catalyst 2.0 mol% using exotherm steering and DoE target yield >= 94%, split into 3 aliquots, run parallel GC, HPLC, and XRM, then consolidate",
                    "workflow_id": "api_compiled_wf",
                    "execute": True,
                    "run_id": "sprint7-compiled-run",
                },
            )
            self.assertEqual(code, 200)
            comp_data = json.loads(comp_body)
            self.assertEqual(
                comp_data["execution_result"]["status"],
                "COMPLETED",
            )

            # 2. POST /active-learning/propose
            code, _, al_body = await _http_request(
                host,
                port,
                "POST",
                "/active-learning/propose",
                {
                    "acquisition": "EXPECTED_IMPROVEMENT",
                    "history": [
                        {
                            "parameters": {"reaction_temp_c": 75.0, "catalyst_mol_pct": 1.0},
                            "metrics": {"conversion_yield_pct": 83.4},
                        }
                    ],
                },
            )
            self.assertEqual(code, 200)
            al_data = json.loads(al_body)
            self.assertIn("recommended_next_parameters", al_data)
            self.assertGreater(len(al_data["predictions"]), 4)

            # 3. GET /streams/telemetry-stats
            code, _, st_body = await _http_request(
                host, port, "GET", "/streams/telemetry-stats"
            )
            self.assertEqual(code, 200)
            st_data = json.loads(st_body)
            self.assertGreater(st_data["raw_samples_ingested"], 10)
            self.assertIn("window_aggregates", st_data)

            # 4. GET /manuscript/sprint7-compiled-run
            code, _, ms_body = await _http_request(
                host, port, "GET", "/manuscript/sprint7-compiled-run"
            )
            self.assertEqual(code, 200)
            ms_data = json.loads(ms_body)
            self.assertIn("## 1. Abstract", ms_data["markdown_manuscript"])
            self.assertIn("\\documentclass[11pt]{article}", ms_data["latex_manuscript"])
            self.assertTrue(
                ms_data["compliance_certificate"]["audit_ledger_verified"]
            )
        finally:
            await server.stop()


if __name__ == "__main__":
    unittest.main()
