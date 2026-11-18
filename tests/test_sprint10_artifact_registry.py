"""Sprint 10 unit tests: Workflow Artifact Registry (Objective C)."""

from __future__ import annotations

import asyncio
import unittest

from intersect_workflow import (
    ArtifactDescriptor,
    ArtifactKind,
    ArtifactManifest,
    TierkreisGraph,
    TierkreisRuntimeAdapter,
    TierkreisWorkerKind,
    WorkflowArtifactRegistry,
    verify_artifact,
    verify_artifact_hash,
)


class TestSprint10ArtifactRegistry(unittest.TestCase):
    """Verifies reproducible content-addressed artifact registration, versioning, and manifests."""

    def test_register_all_six_artifact_categories_with_provenance(self) -> None:
        reg = WorkflowArtifactRegistry()
        categories = [
            ("in_1", "Input Dataset", ArtifactKind.INPUT_DATASET, {"samples": [1, 2, 3]}, 0),
            ("circ_1", "HUGR Circuit", ArtifactKind.COMPILED_CIRCUIT, {"gates": 20}, 1),
            ("meas_1", "Bitstrings", ArtifactKind.MEASUREMENT_RESULT, {"000": 512, "111": 512}, 2),
            ("cal_1", "Calibration", ArtifactKind.CALIBRATION_FILE, {"t1_us": 210}, 0),
            ("rec_1", "Receipt", ArtifactKind.RECEIPT, {"shots": 1024}, 2),
            ("aud_1", "Audit Trail", ArtifactKind.AUDIT_TRAIL, [{"index": 0}], 3),
        ]
        for aid, name, kind, payload, wave in categories:
            desc = reg.register_artifact(
                artifact_id=aid,
                name=name,
                kind=kind,
                content=payload,
                creator_node=f"node_{aid}",
                workflow_wave=wave,
            )
            self.assertIsInstance(desc, ArtifactDescriptor)
            self.assertEqual(len(desc.sha256), 64)
            self.assertTrue(desc.creation_timestamp)
            self.assertEqual(desc.creator_node, f"node_{aid}")
            self.assertEqual(desc.workflow_wave, wave)
            ok, err = verify_artifact_hash(desc, payload)
            self.assertTrue(ok, err)

        self.assertEqual(len(reg.descriptors), 6)
        self.assertEqual(len(reg.list_by_kind(ArtifactKind.COMPILED_CIRCUIT)), 1)

    def test_artifact_versioning_across_waves(self) -> None:
        reg = WorkflowArtifactRegistry()
        d1 = reg.register_artifact(
            artifact_id="iterative_posteriors",
            name="Wave 1 Posterior",
            kind=ArtifactKind.MEASUREMENT_RESULT,
            content={"iteration": 1, "fidelity": 0.91},
            creator_node="doe_wave_1",
            workflow_wave=1,
        )
        sha_v1 = d1.sha256

        d2 = reg.register_artifact(
            artifact_id="iterative_posteriors",
            name="Wave 2 Posterior",
            kind=ArtifactKind.MEASUREMENT_RESULT,
            content={"iteration": 2, "fidelity": 0.984},
            creator_node="doe_wave_2",
            workflow_wave=2,
        )
        self.assertEqual(len(d2.versions), 2)
        self.assertNotEqual(sha_v1, d2.sha256)
        self.assertEqual(d2.versions[0].version, 1)
        self.assertEqual(d2.versions[0].sha256, sha_v1)
        self.assertEqual(d2.versions[1].version, 2)
        self.assertEqual(d2.versions[1].workflow_wave, 2)
        self.assertIn(b"0.91", reg.get_bytes("iterative_posteriors", version=1))
        self.assertIn(b"0.984", reg.get_bytes("iterative_posteriors", version=2))

    def test_artifact_manifest_deterministic_sha256_and_roundtrip(self) -> None:
        reg = WorkflowArtifactRegistry()
        reg.register_artifact(
            artifact_id="b_result",
            name="Result B",
            kind=ArtifactKind.MEASUREMENT_RESULT,
            content={"y": 2},
            creator_node="worker_b",
            workflow_wave=2,
            creation_timestamp="2026-11-18T12:00:00+00:00",
        )
        reg.register_artifact(
            artifact_id="a_circuit",
            name="Circuit A",
            kind=ArtifactKind.COMPILED_CIRCUIT,
            content={"x": 1},
            creator_node="worker_a",
            workflow_wave=1,
            creation_timestamp="2026-11-18T12:00:00+00:00",
        )
        manifest = reg.build_manifest(
            workflow_id="wf_demo",
            execution_id="exec_001",
            manifest_id="man_001",
            created_at="2026-11-18T12:01:00+00:00",
        )
        self.assertEqual(len(manifest.manifest_sha256), 64)
        reloaded = ArtifactManifest.from_dict(manifest.to_dict())
        self.assertEqual(manifest.manifest_sha256, reloaded.compute_manifest_sha256())
        self.assertEqual(manifest.to_canonical_json(), reloaded.to_canonical_json())

    def test_tierkreis_runtime_populates_artifact_registry_automatically(self) -> None:
        g = TierkreisGraph(name="registry_capture_workflow")
        c = g.task(
            TierkreisWorkerKind.PYTKET_WORKER,
            "compile_circuit",
            inputs={"logical_2q_gates": 20},
            node_id="compile_step",
        )
        s = g.task(
            TierkreisWorkerKind.GUPPY_WORKER,
            "run_selene",
            inputs={"compiled": c, "qccd_2q_gates": 20},
            node_id="selene_step",
        )
        q = g.task(
            TierkreisWorkerKind.QUANTINUUM_WORKER,
            "mermin_seed",
            inputs={"selene": s, "shots_per_setting": 2048, "ghz_visibility": 0.96},
            node_id="entropy_step",
        )
        g.finish_with_outputs(compiled=c, selene=s, entropy=q)

        adapter = TierkreisRuntimeAdapter()
        run_res = asyncio.run(adapter.run_graph(g, inputs={"logical_2q_gates": 20}))
        reg: WorkflowArtifactRegistry = run_res["artifact_registry"]
        manifest: ArtifactManifest = run_res["artifact_manifest"]

        self.assertIn("workflow_inputs", manifest.artifacts)
        self.assertIn("calibration_quantinuum", manifest.artifacts)
        self.assertIn("circuit_compile_step", manifest.artifacts)
        self.assertIn("result_selene_step", manifest.artifacts)
        self.assertIn("hw_receipt_selene_step", manifest.artifacts)
        self.assertIn("entropy_receipt_entropy_step", manifest.artifacts)
        self.assertIn("nexus_audit_trail", manifest.artifacts)
        self.assertEqual(len(reg.descriptors), len(manifest.artifacts))

    def test_registry_validation_errors_on_invalid_inputs(self) -> None:
        reg = WorkflowArtifactRegistry()
        with self.assertRaises(ValueError):
            reg.register_artifact(
                artifact_id="",
                name="Bad",
                kind=ArtifactKind.INPUT_DATASET,
                content={},
                creator_node="n",
            )
        with self.assertRaises(ValueError):
            reg.register_artifact(
                artifact_id="neg_wave",
                name="Bad Wave",
                kind=ArtifactKind.INPUT_DATASET,
                content={},
                creator_node="n",
                workflow_wave=-1,
            )
        with self.assertRaises(KeyError):
            reg.get_bytes("nonexistent_id")

    def test_ac_c1_c2_c3_registration_duplicate_detection_and_tamper_detection(self) -> None:
        registry = WorkflowArtifactRegistry()
        payload = {"counts": {"000": 1024, "111": 1024}}

        rec = registry.register_artifact(
            artifact_id="ghz_counts",
            content=payload,
            producing_node="quantinuum_worker",
            wave_id=2,
        )
        # AC-C1
        self.assertTrue(registry.contains("ghz_counts"))
        self.assertEqual(rec.producing_node, "quantinuum_worker")
        self.assertEqual(rec.wave_id, 2)
        self.assertTrue(rec.timestamp)

        # AC-C2: Duplicate registration does not create duplicate records
        registry.register_artifact(
            artifact_id="ghz_counts",
            content=payload,
            producing_node="quantinuum_worker",
            wave_id=2,
        )
        self.assertEqual(registry.artifact_count(), 1)
        self.assertEqual(len(rec.versions), 1)

        # AC-C3: Tampering invalidates verification
        self.assertTrue(registry.verify_artifact("ghz_counts"))
        self.assertFalse(verify_artifact(rec, {"counts": {"000": 999, "111": 1049}}))
        self.assertFalse(registry.verify_artifact("ghz_counts", {"tampered": True}))


if __name__ == "__main__":
    unittest.main()
