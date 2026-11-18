"""Sprint 10 unit tests: Tierkreis Serialization, Capsules & Visualization (Objectives B, D, G)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from intersect_workflow import (
    AuditChainRenderer,
    TierkreisGraph,
    TierkreisRuntimeAdapter,
    TierkreisWorkerKind,
    WorkflowCapsule,
    WorkflowGraphRenderer,
    verify_capsule_integrity,
)


def _build_reference_hybrid_graph() -> TierkreisGraph:
    g = TierkreisGraph(name="sprint10_portable_capsule_graph")
    entropy = g.task(
        TierkreisWorkerKind.QUANTINUUM_WORKER,
        "certify_mermin_m3",
        inputs={
            "shots_per_setting": g.input_ref("shots_per_setting", "int"),
            "ghz_visibility": 0.96,
            "seed_bytes": 64,
        },
        node_id="entropy_node",
    )
    compile_node = g.task(
        TierkreisWorkerKind.PYTKET_WORKER,
        "compile_qccd_vs_heavy_hex",
        inputs={
            "entropy_ref": entropy,
            "logical_2q_gates": g.input_ref("logical_2q_gates", "int"),
        },
        node_id="compile_node",
    )
    exec_q = g.task(
        TierkreisWorkerKind.GUPPY_WORKER,
        "execute_quantinuum_selene",
        inputs={
            "compiled": compile_node,
            "qccd_2q_gates": 20,
            "physical_2q_error": 0.00079,
        },
        node_id="execute_quantinuum",
    )
    exec_ibm = g.task(
        TierkreisWorkerKind.AER_WORKER,
        "execute_ibm_heron",
        inputs={
            "compiled": compile_node,
            "heron_f_joint": 0.633423,
        },
        node_id="execute_ibm",
    )
    verify_node = g.task(
        TierkreisWorkerKind.NEXUS_WORKER,
        "verify_and_package_nexus",
        inputs={
            "q_arm": exec_q,
            "ibm_arm": exec_ibm,
            "shots_per_setting": 2048,
            "ghz_visibility": 0.96,
            "seed_bytes": 64,
        },
        node_id="verify_node",
    )
    return g.finish_with_outputs(
        entropy=entropy,
        compiled=compile_node,
        quantinuum=exec_q,
        ibm=exec_ibm,
        nexus_verified=verify_node,
    )


class TestSprint10CapsulesAndVisualization(unittest.TestCase):
    """Verifies TierkreisGraph serialization, WorkflowCapsule exports, replay, and renderers."""

    def test_tierkreis_graph_json_canonical_json_and_sha256(self) -> None:
        g1 = _build_reference_hybrid_graph()
        raw_json = g1.to_json()
        canon_json = g1.to_canonical_json()
        digest_1 = g1.sha256()

        self.assertEqual(len(digest_1), 64)
        self.assertNotIn("\n", canon_json)

        g2 = TierkreisGraph.from_json(raw_json)
        self.assertEqual(g2.sha256(), digest_1)
        self.assertEqual(g2.to_canonical_json(), canon_json)
        self.assertEqual(sorted(g2.tasks.keys()), sorted(g1.tasks.keys()))
        self.assertEqual(g2.tasks["compile_node"].upstream_node_ids(), ["entropy_node"])

    def test_workflow_capsule_json_ndjson_and_deterministic_targz_exports(self) -> None:
        g = _build_reference_hybrid_graph()
        inputs = {"shots_per_setting": 2048, "logical_2q_gates": 20}
        adapter = TierkreisRuntimeAdapter()
        run_res = asyncio.run(adapter.run_graph(g, inputs=inputs))
        capsule = WorkflowCapsule.from_run_result(g, inputs, run_res)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            json_path = tmp / "capsule.json"
            ndjson_path = tmp / "capsule.ndjson"
            tar1_path = tmp / "capsule_1.tar.gz"
            tar2_path = tmp / "capsule_2.tar.gz"

            capsule.export_json(json_path)
            capsule.export_ndjson(ndjson_path)
            capsule.export_tar_gz(tar1_path)
            capsule.export_tar_gz(tar2_path)

            # Deterministic reproducible tarball bytes
            self.assertEqual(tar1_path.read_bytes(), tar2_path.read_bytes())

            c_from_json = WorkflowCapsule.from_json(json_path)
            c_from_ndjson = WorkflowCapsule.from_ndjson(ndjson_path)
            c_from_tar = WorkflowCapsule.from_tar_gz(tar1_path)

            self.assertEqual(c_from_json.capsule_sha256, capsule.capsule_sha256)
            self.assertEqual(c_from_ndjson.capsule_sha256, capsule.capsule_sha256)
            self.assertEqual(c_from_tar.capsule_sha256, capsule.capsule_sha256)

            ok, err = verify_capsule_integrity(c_from_tar)
            self.assertTrue(ok, err)

    def test_capsule_reproduces_workflow_execution_deterministically(self) -> None:
        g = _build_reference_hybrid_graph()
        inputs = {"shots_per_setting": 2048, "logical_2q_gates": 20}
        adapter = TierkreisRuntimeAdapter()
        run_res = asyncio.run(adapter.run_graph(g, inputs=inputs))
        capsule = WorkflowCapsule.from_run_result(g, inputs, run_res)

        replay_report = capsule.reproduce()
        self.assertTrue(replay_report["reproduced"])
        self.assertTrue(replay_report["graph_sha256_verified"])
        self.assertTrue(replay_report["outputs_match"])
        self.assertEqual(replay_report["status"], "COMPLETED")
        self.assertEqual(len(replay_report["execution_waves"]), 4)

    def test_capsule_reproduce_detects_tampered_graph_hash(self) -> None:
        g = _build_reference_hybrid_graph()
        inputs = {"shots_per_setting": 2048, "logical_2q_gates": 20}
        adapter = TierkreisRuntimeAdapter()
        run_res = asyncio.run(adapter.run_graph(g, inputs=inputs))
        capsule = WorkflowCapsule.from_run_result(g, inputs, run_res)

        capsule.tierkreis_graph["name"] = "tampered_graph_name"
        replay_report = capsule.reproduce()
        self.assertFalse(replay_report["reproduced"])
        self.assertIn("mismatch", replay_report["reason"])

    def test_workflow_graph_renderer_mermaid_graphviz_plantuml_json(self) -> None:
        g = _build_reference_hybrid_graph()
        renderer = WorkflowGraphRenderer(g)

        mermaid = renderer.render("mermaid")
        self.assertTrue(mermaid.startswith("graph TD"))
        self.assertIn("entropy_node-->compile_node", mermaid)
        self.assertIn("compile_node-->execute_quantinuum", mermaid)

        dot = renderer.render("graphviz")
        self.assertIn("digraph", dot)
        self.assertIn("entropy_node -> compile_node;", dot)

        puml = renderer.render("plantuml")
        self.assertTrue(puml.startswith("@startuml"))
        self.assertTrue(puml.endswith("@enduml"))

        as_json = json.loads(renderer.render("json"))
        self.assertEqual(as_json["workflow_name"], "sprint10_portable_capsule_graph")
        self.assertEqual(len(as_json["nodes"]), 5)

    def test_audit_chain_renderer_mermaid_graphviz_plantuml_json(self) -> None:
        g = _build_reference_hybrid_graph()
        adapter = TierkreisRuntimeAdapter()
        run_res = asyncio.run(
            adapter.run_graph(g, inputs={"shots_per_setting": 2048, "logical_2q_gates": 20})
        )
        audit_renderer = AuditChainRenderer(run_res["audit_chain"])

        mermaid = audit_renderer.render("mermaid")
        self.assertIn("graph TD", mermaid)
        self.assertIn("B0-->B1", mermaid)

        dot = audit_renderer.render("graphviz")
        self.assertIn("digraph NexusAuditChain", dot)
        self.assertIn("B0 -> B1;", dot)

        puml = audit_renderer.render("plantuml")
        self.assertIn("@startuml", puml)
        self.assertIn("B0 --> B1", puml)

        parsed = json.loads(audit_renderer.render("json"))
        self.assertEqual(parsed["block_count"], len(run_res["audit_chain"].blocks))

    def test_ac_d1_d2_d3_capsule_export_rehydration_and_tamper_failure(self) -> None:
        g = _build_reference_hybrid_graph()
        inputs = {"shots_per_setting": 2048, "logical_2q_gates": 20}
        adapter = TierkreisRuntimeAdapter()
        run_res = asyncio.run(adapter.run_graph(g, inputs=inputs))
        capsule = WorkflowCapsule.from_run_result(g, inputs, run_res)

        with tempfile.TemporaryDirectory() as tmpdir:
            cap_path = Path(tmpdir) / "capsule.json"
            raw_json = capsule.export_json(cap_path)
            exported_obj = json.loads(raw_json)

            # AC-D1: Required top-level views present
            for req_key in ("workflow", "graph", "receipts", "artifacts", "audit_chain"):
                self.assertIn(req_key, exported_obj)

            # AC-D2: Rehydrate via WorkflowCapsule.load() and verify() == True
            rehydrated = WorkflowCapsule.load(cap_path)
            self.assertTrue(rehydrated.verify())

            # AC-D3: Manual modification fails validation
            exported_obj["workflow"]["name"] = "manually_tampered_workflow"
            tampered_path = Path(tmpdir) / "tampered_capsule.json"
            tampered_path.write_text(json.dumps(exported_obj), encoding="utf-8")
            tampered_cap = WorkflowCapsule.load(tampered_path)
            self.assertFalse(tampered_cap.verify())

            # Exercise convenience properties and multi-format WorkflowCapsule.load()
            self.assertEqual(capsule.workflow["workflow_id"], g.name)
            self.assertEqual(capsule.graph["name"], g.name)
            self.assertIn("hardware", capsule.receipts)
            self.assertIn("artifacts", capsule.artifacts)
            self.assertGreater(len(capsule.audit_chain), 0)

            nd_path = Path(tmpdir) / "cap.ndjson"
            tgz_path = Path(tmpdir) / "cap.tar.gz"
            nd_str = capsule.export_ndjson(nd_path)
            capsule.export_tar_gz(tgz_path)

            self.assertTrue(WorkflowCapsule.load(nd_path).verify())
            self.assertTrue(WorkflowCapsule.load(tgz_path).verify())
            self.assertTrue(WorkflowCapsule.load(str(tgz_path)).verify())
            self.assertTrue(WorkflowCapsule.load(nd_str).verify())
            self.assertTrue(WorkflowCapsule.load(capsule.to_dict()).verify())

            # Alias-only rehydration (without workflow_definition / tierkreis_graph keys)
            alias_only = {
                "capsule_id": capsule.capsule_id,
                "execution_id": capsule.execution_id,
                "nonce": capsule.nonce,
                "created_at": capsule.created_at,
                "workflow": capsule.workflow,
                "inputs": capsule.inputs,
                "outputs": capsule.outputs,
                "graph": capsule.graph,
                "tierkreis_graph_sha256": capsule.tierkreis_graph_sha256,
                "audit_chain": capsule.audit_chain,
                "receipts": capsule.receipts,
                "artifacts": capsule.artifacts,
                "artifact_blobs": capsule.artifact_blobs,
                "capsule_sha256": capsule.capsule_sha256,
                "signature_hmac_sha256": capsule.signature_hmac_sha256,
            }
            self.assertTrue(WorkflowCapsule.load(alias_only).verify())


if __name__ == "__main__":
    unittest.main()
