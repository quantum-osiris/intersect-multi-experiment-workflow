"""Sprint 9 unit tests: Quantinuum Tierkreis Hybrid Quantum-Classical Graph & Nexus/Mermin-M3 Bridge."""

from __future__ import annotations

import asyncio
import unittest

from intersect_workflow import (
    MerminM3QuantumOriginEngine,
    TierkreisGraph,
    TierkreisRuntimeAdapter,
    TierkreisWorkerKind,
)


class TestSprint9TierkreisNexusBridge(unittest.TestCase):
    """Verifies Tierkreis computational graph compilation, worker execution, and Mermin-M3 seed certification."""

    def test_mermin_m3_quantum_origin_seed_certification_and_fail_closed(self) -> None:
        # High-visibility 3-qubit GHZ state violates classical bound |M3| <= 2.0 at >5 sigma
        cert = MerminM3QuantumOriginEngine.evaluate_and_extract_seed(
            shots_per_setting=2048,
            ghz_visibility=0.96,
            output_bytes=64,
            confidence_z=5.0,
        )
        self.assertTrue(cert["certified"])
        self.assertEqual(cert["evidence_class"], "SIMULATED")
        self.assertFalse(cert["hardware"])
        self.assertGreater(cert["m3_raw"], 3.80)
        self.assertGreater(cert["m3_lower_bound"], 2.0)
        self.assertGreater(cert["z_sigma_above_classical"], 5.0)
        self.assertGreater(cert["certified_min_entropy_per_round"], 0.4)
        self.assertEqual(cert["seed_num_bytes"], 64)
        self.assertEqual(len(cert["seed_sha256"]), 64)

        # Low-visibility classical state (visibility = 0.45 => M3 = 1.80 <= 2.0) fails closed
        classical = MerminM3QuantumOriginEngine.evaluate_and_extract_seed(
            shots_per_setting=2048,
            ghz_visibility=0.45,
            output_bytes=64,
            confidence_z=5.0,
        )
        self.assertFalse(classical["certified"])
        self.assertEqual(classical["certified_min_entropy_per_round"], 0.0)

    def test_tierkreis_hybrid_graph_compilation_and_execution_waves(self) -> None:
        g = TierkreisGraph(name="osiris_hp004_qec001_tierkreis_comparison")

        # Wave 1: pytket_worker compiles 8Q hierarchical tree for QCCD vs. Heavy-Hex
        tket_out = g.task(
            worker=TierkreisWorkerKind.PYTKET_WORKER,
            function_name="compile_hierarchical_8q_tree",
            inputs={
                "logical_2q_gates": g.input_ref("logical_2q_gates", "int"),
            },
            node_id="pytket_routing",
        )

        # Wave 2 (Parallel):
        # - guppy_worker runs Selene emulation with QCCD all-to-all fidelity
        # - aer_worker runs IBM Heron r2 reference benchmark (32 ISA CZ gates)
        # - quantinuum_worker certifies Mermin-M3 entropy seed
        guppy_out = g.task(
            worker=TierkreisWorkerKind.GUPPY_WORKER,
            function_name="run_selene_hp004_emulation",
            inputs={
                "routing_ref": tket_out,
                "qccd_2q_gates": 20,
                "physical_2q_error": 0.00079,
            },
            node_id="guppy_selene_arm_a",
        )
        aer_out = g.task(
            worker=TierkreisWorkerKind.AER_WORKER,
            function_name="run_heron_r2_reference",
            inputs={
                "routing_ref": tket_out,
                "heron_f_joint": 0.633423,
            },
            node_id="aer_heron_arm_b",
        )
        qorigin_out = g.task(
            worker=TierkreisWorkerKind.QUANTINUUM_WORKER,
            function_name="certify_mermin_m3_seed",
            inputs={
                "routing_ref": tket_out,
                "shots_per_setting": 4096,
                "ghz_visibility": 0.97,
                "seed_bytes": 64,
            },
            node_id="quantum_origin_m3",
        )

        # Wave 3: nexus_worker packages multi-backend comparison & Mermin-certified receipt
        nexus_out = g.task(
            worker=TierkreisWorkerKind.NEXUS_WORKER,
            function_name="package_nexus_provenance_bundle",
            inputs={
                "selene": guppy_out,
                "heron": aer_out,
                "mermin": qorigin_out,
                "shots_per_setting": 4096,
                "ghz_visibility": 0.97,
                "seed_bytes": 64,
            },
            node_id="nexus_bundle",
        )

        g.finish_with_outputs(
            routing=tket_out,
            selene_emulation=guppy_out,
            heron_reference=aer_out,
            quantum_origin=qorigin_out,
            nexus_package=nexus_out,
        )

        adapter = TierkreisRuntimeAdapter()
        result = asyncio.run(
            adapter.run_graph(g, inputs={"logical_2q_gates": 20})
        )

        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(len(result["execution_waves"]), 3)
        self.assertEqual(result["execution_waves"][0], ["pytket_routing"])
        self.assertEqual(
            sorted(result["execution_waves"][1]),
            ["aer_heron_arm_b", "guppy_selene_arm_a", "quantum_origin_m3"],
        )
        self.assertEqual(result["execution_waves"][2], ["nexus_bundle"])

        outputs = result["outputs"]
        self.assertEqual(outputs["routing"]["qccd_2q_gates"], 20)
        self.assertEqual(outputs["routing"]["heavy_hex_2q_gates"], 32)
        self.assertEqual(outputs["routing"]["swap_gate_reduction_pct"], 37.5)

        self.assertGreater(outputs["selene_emulation"]["selene_f_joint"], 0.98)
        self.assertTrue(outputs["selene_emulation"]["schmidt_number_ge_3"])
        self.assertTrue(outputs["selene_emulation"]["vollbrecht_werner_ef_gt_1ebit"])

        self.assertAlmostEqual(outputs["heron_reference"]["heron_f_joint"], 0.633423, places=6)
        self.assertTrue(outputs["heron_reference"]["schmidt_number_ge_3"])

        self.assertGreater(outputs["quantum_origin"]["mermin_m3_lower_bound"], 2.0)


if __name__ == "__main__":
    unittest.main()
