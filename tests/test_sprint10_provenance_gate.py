"""Sprint 10 Composite Provenance Release Gate Tests (TM-09)."""

from __future__ import annotations

import asyncio
import unittest

from intersect_workflow import ProvenanceReleaseGate


class TestSprint10ProvenanceGate(unittest.TestCase):
    """Verifies end-to-end TM-01..TM-09 composite provenance release gate."""

    def test_tm09_end_to_end_provenance_release_gate(self) -> None:
        gate = ProvenanceReleaseGate()
        verdict = asyncio.run(gate.execute_gate_async())

        self.assertTrue(verdict["passed"])
        self.assertTrue(verdict["reproduced"])
        self.assertTrue(verdict["mermaid_rendered"])
        self.assertTrue(verdict["dot_rendered"])
        self.assertEqual(verdict["comparator_winner"], "Quantinuum")
        self.assertGreaterEqual(verdict["artifact_count"], 8)
        self.assertGreaterEqual(verdict["audit_blocks"], 6)
        self.assertEqual(len(verdict["release_receipt_sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
