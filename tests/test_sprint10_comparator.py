"""Sprint 10 unit tests: Experiment Comparator & Quantum Origin Ingestion (Objectives E & F)."""

from __future__ import annotations

import copy
import unittest

from intersect_workflow import (
    ComparatorMetric,
    ExperimentArm,
    ExperimentComparator,
    MetricOptimizationDirection,
    QuantumOriginEvidenceIngestor,
    QuantumOriginValidationError,
)


class TestSprint10ComparatorAndQuantumOrigin(unittest.TestCase):
    """Verifies ExperimentComparator across 7 metrics and fail-closed Quantum Origin ingestion."""

    def test_default_quantinuum_vs_ibm_comparison_across_seven_metrics(self) -> None:
        comparator = ExperimentComparator()
        report = comparator.compare(arm_a="Quantinuum", arm_b="IBM")

        self.assertEqual(report["winner"], "Quantinuum")
        self.assertIn("metrics", report)
        self.assertIn("evidence", report)
        for metric_key in (
            "fidelity",
            "circuit_depth",
            "two_qubit_gate_count",
            "estimated_runtime_sec",
            "swap_overhead_pct",
            "entropy_rate",
            "cost_estimate",
        ):
            self.assertIn(metric_key, report["metrics"])

        self.assertEqual(report["metrics"]["fidelity"]["metric_winner"], "Quantinuum")
        self.assertEqual(report["metrics"]["swap_overhead_pct"]["metric_winner"], "Quantinuum")
        self.assertEqual(report["metrics"]["cost_estimate"]["metric_winner"], "IBM")
        self.assertEqual(len(report["evidence"]["comparison_sha256"]), 64)
        # AC-E2 & AC-E3: Attribute access & deterministic repeated outcomes
        self.assertIsNotNone(report.evidence)
        report_2 = comparator.compare(arm_a="Quantinuum", arm_b="IBM")
        self.assertEqual(report.winner, report_2.winner)
        self.assertEqual(report.scores, report_2.scores)

    def test_custom_cost_and_throughput_weights_shift_comparator_winner(self) -> None:
        budget_metrics = [
            ComparatorMetric("cost_estimate", MetricOptimizationDirection.LOWER_IS_BETTER, weight=0.65),
            ComparatorMetric("estimated_runtime_sec", MetricOptimizationDirection.LOWER_IS_BETTER, weight=0.25),
            ComparatorMetric("fidelity", MetricOptimizationDirection.HIGHER_IS_BETTER, weight=0.10),
        ]
        comparator = ExperimentComparator(metrics=budget_metrics)
        report = comparator.compare(arm_a="Quantinuum", arm_b="IBM")
        self.assertEqual(report["winner"], "IBM")

    def test_custom_experiment_arms_registration_and_direct_comparison(self) -> None:
        arm_h2 = ExperimentArm(
            name="Quantinuum-H2",
            provider="Quantinuum",
            backend_id="quantinuum_h2_1",
            fidelity=0.979,
            circuit_depth=14,
            two_qubit_gate_count=20,
            estimated_runtime_sec=2.1,
            swap_overhead_pct=0.0,
            entropy_rate=0.58,
            cost_estimate=22.0,
        )
        arm_heron = ExperimentArm(
            name="IBM-Marrakesh",
            provider="IBM Quantum",
            backend_id="ibm_marrakesh",
            fidelity=0.651,
            circuit_depth=28,
            two_qubit_gate_count=32,
            estimated_runtime_sec=0.85,
            swap_overhead_pct=37.5,
            entropy_rate=0.33,
            cost_estimate=6.8,
        )
        comparator = ExperimentComparator(arms=[arm_h2, arm_heron])
        res = comparator.compare(arm_a="Quantinuum-H2", arm_b="IBM-Marrakesh")
        self.assertEqual(res["winner"], "Quantinuum-H2")

    def test_quantum_origin_evidence_ingestion_valid_hardware_and_simulated_bundles(self) -> None:
        ingestor = QuantumOriginEvidenceIngestor()
        counts = ingestor.synthesize_ghz_counts(shots_per_setting=4096, visibility=0.97)

        # Valid HARDWARE bundle with authoritative job_id
        hw_bundle = ingestor.build_evidence_bundle(
            counts,
            provider="Quantinuum Quantum Origin",
            evidence_class="HARDWARE",
            job_id="qo-h2-job-20261118-001",
            signing_key="test-qo-secret",
        )
        verified_hw = ingestor.ingest(hw_bundle, signing_key="test-qo-secret")
        self.assertEqual(verified_hw.evidence_class, "HARDWARE")
        self.assertEqual(verified_hw.job_id, "qo-h2-job-20261118-001")
        self.assertGreater(verified_hw.mermin_evaluation["m3_lower_bound"], 2.0)

        # Valid SIMULATED bundle with job_id=None
        sim_bundle = ingestor.build_evidence_bundle(
            counts,
            provider="Quantinuum Quantum Origin",
            evidence_class="SIMULATED",
            job_id=None,
        )
        verified_sim = ingestor.ingest(sim_bundle)
        self.assertEqual(verified_sim.evidence_class, "SIMULATED")
        self.assertIsNone(verified_sim.job_id)

    def test_quantum_origin_ingestion_fails_closed_on_missing_or_classical_evidence(self) -> None:
        ingestor = QuantumOriginEvidenceIngestor()

        # Missing raw_counts / receipt
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest({"provider": "Quantinuum Quantum Origin", "job_id": "x"})

        # Classical visibility (0.45 => M3 = 1.80 <= 2.0)
        classical_counts = ingestor.synthesize_ghz_counts(
            shots_per_setting=2048, visibility=0.45
        )
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.build_evidence_bundle(classical_counts)

        # Missing basis setting in raw_counts
        valid_counts = ingestor.synthesize_ghz_counts(shots_per_setting=2048, visibility=0.96)
        valid_bundle = ingestor.build_evidence_bundle(valid_counts)
        incomplete = copy.deepcopy(valid_bundle)
        del incomplete["raw_counts"]["YYX"]
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(incomplete)

    def test_quantum_origin_ingestion_fails_closed_on_modified_receipt_or_counts(self) -> None:
        ingestor = QuantumOriginEvidenceIngestor()
        counts = ingestor.synthesize_ghz_counts(shots_per_setting=2048, visibility=0.96)
        bundle = ingestor.build_evidence_bundle(
            counts,
            evidence_class="HARDWARE",
            job_id="qo-job-777",
            signing_key="qo-hmac-key",
        )

        # Tamper a single shot count in raw_counts
        tampered_counts = copy.deepcopy(bundle)
        tampered_counts["raw_counts"]["XXX"]["000"] += 1
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(tampered_counts, signing_key="qo-hmac-key")

        # Tamper m3_lower_bound in receipt
        tampered_receipt = copy.deepcopy(bundle)
        tampered_receipt["receipt"]["m3_lower_bound"] = 3.999999
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(tampered_receipt, signing_key="qo-hmac-key")

        # Wrong HMAC key
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(bundle, signing_key="wrong-hmac-key")


if __name__ == "__main__":
    unittest.main()
