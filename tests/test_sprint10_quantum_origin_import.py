"""Sprint 10 Acceptance Tests: Epic F (Quantum Origin Evidence Ingestion)."""

from __future__ import annotations

import copy
import unittest

from intersect_workflow import (
    QuantumOriginEvidenceIngestor,
    QuantumOriginValidationError,
    validate_receipt,
)


class TestSprint10QuantumOriginImport(unittest.TestCase):
    """Verifies AC-F1, AC-F2, AC-F3 and fail-closed edge cases on Quantum Origin imports."""

    def test_ac_f1_incomplete_submissions_fail_closed(self) -> None:
        ingestor = QuantumOriginEvidenceIngestor()
        counts = ingestor.synthesize_ghz_counts(shots_per_setting=2048, visibility=0.96)
        valid_bundle = ingestor.build_evidence_bundle(counts, signing_key="qo-key")
        self.assertTrue(validate_receipt(valid_bundle, signing_key="qo-key"))

        for missing_field in ("provider", "receipt", "signature"):
            incomplete = copy.deepcopy(valid_bundle)
            incomplete.pop(missing_field, None)
            if missing_field == "signature" and "receipt" in incomplete:
                incomplete["receipt"].pop("signature_hmac_sha256", None)
            self.assertFalse(validate_receipt(incomplete, signing_key="qo-key"))

        # Missing both counts and raw_counts
        no_counts = copy.deepcopy(valid_bundle)
        no_counts.pop("counts", None)
        no_counts.pop("raw_counts", None)
        self.assertFalse(validate_receipt(no_counts, signing_key="qo-key"))

    def test_ac_f2_mermin_bound_enforcement_and_certification(self) -> None:
        ingestor = QuantumOriginEvidenceIngestor()
        quantum_counts = ingestor.synthesize_ghz_counts(
            shots_per_setting=4096, visibility=0.97
        )
        bundle = ingestor.build_evidence_bundle(
            quantum_counts,
            evidence_class="HARDWARE",
            job_id="qo-quantinuum-h2-9001",
            signing_key="qo-key",
        )
        evidence = ingestor.ingest(bundle, signing_key="qo-key")
        self.assertGreater(evidence.m3_lower_bound, 2.0)
        self.assertTrue(evidence.certified)
        self.assertEqual(evidence.to_dict()["certified"], True)

        # Classical visibility fails closed
        classical_counts = ingestor.synthesize_ghz_counts(
            shots_per_setting=2048, visibility=0.40
        )
        fake_classical_bundle = copy.deepcopy(bundle)
        fake_classical_bundle["counts"] = classical_counts
        fake_classical_bundle["raw_counts"] = classical_counts
        self.assertFalse(validate_receipt(fake_classical_bundle, signing_key="qo-key"))

    def test_ac_f3_evidence_hash_verification_and_tamper_rejection(self) -> None:
        ingestor = QuantumOriginEvidenceIngestor()
        counts = ingestor.synthesize_ghz_counts(shots_per_setting=2048, visibility=0.96)
        bundle = ingestor.build_evidence_bundle(counts, signing_key="qo-key")
        ingested = ingestor.ingest(bundle, signing_key="qo-key")
        self.assertEqual(ingested.receipt_hash, ingested.recomputed_hash)

        # Tampered receipt_sha256 fails closed
        bad_hash = copy.deepcopy(bundle)
        bad_hash["receipt"]["receipt_sha256"] = "f" * 64
        self.assertFalse(validate_receipt(bad_hash, signing_key="qo-key"))
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(bad_hash, signing_key="qo-key")

    def test_malformed_bitstrings_shots_and_envelope_mismatches_fail_closed(self) -> None:
        ingestor = QuantumOriginEvidenceIngestor()
        counts = ingestor.synthesize_ghz_counts(shots_per_setting=2048, visibility=0.96)
        bundle = ingestor.build_evidence_bundle(counts, signing_key="qo-key")

        # Invalid bitstring
        bad_bits = copy.deepcopy(bundle)
        bad_bits["counts"]["XXX"]["0101"] = 10
        bad_bits["raw_counts"]["XXX"]["0101"] = 10
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(bad_bits, signing_key="qo-key")

        # Float shot count rejected
        float_shots = copy.deepcopy(bundle)
        float_shots["counts"]["XXX"]["000"] = 12.5
        float_shots["raw_counts"]["XXX"]["000"] = 12.5
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(float_shots, signing_key="qo-key")

        # Disagreement between counts and raw_counts
        mismatch_counts = copy.deepcopy(bundle)
        mismatch_counts["counts"]["XXX"]["000"] += 1
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(mismatch_counts, signing_key="qo-key")

        # Unexpected extra basis
        extra_basis = copy.deepcopy(bundle)
        extra_basis["counts"]["ZZZ"] = {"000": 2048}
        extra_basis["raw_counts"]["ZZZ"] = {"000": 2048}
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(extra_basis, signing_key="qo-key")

        # Insufficient shots (< 64)
        tiny_shots = copy.deepcopy(bundle)
        tiny_shots["counts"]["XXX"] = {"000": 10, "111": 10}
        tiny_shots["raw_counts"]["XXX"] = {"000": 10, "111": 10}
        with self.assertRaises(QuantumOriginValidationError):
            ingestor.ingest(tiny_shots, signing_key="qo-key")


if __name__ == "__main__":
    unittest.main()
