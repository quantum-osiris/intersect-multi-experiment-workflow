"""Sprint 10 Acceptance Tests: Epic B (Graph Serialization) & Epic G (Visualization)."""

from __future__ import annotations

import asyncio
import json
import unittest

from intersect_workflow import (
    AuditChainRenderer,
    TierkreisGraph,
    TierkreisRuntimeAdapter,
    TierkreisWorkerKind,
    WorkflowGraphRenderer,
    build_acl_workflow_plan,
)


class TestSprint10GraphSerialization(unittest.TestCase):
    """Verifies AC-B1, AC-B2, AC-B3 and AC-G1, AC-G2, AC-G3."""

    def _make_graph(self, reverse_insertion: bool = False) -> TierkreisGraph:
        g = TierkreisGraph(name="canonical_serialization_demo")
        if not reverse_insertion:
            n_ent = g.task(
                TierkreisWorkerKind.QUANTINUUM_WORKER,
                "mermin_entropy",
                inputs={"shots_per_setting": 2048, "ghz_visibility": 0.96},
                node_id="node_a_entropy",
                metadata={"stage": "entropy", "tags": ["pqc", "mermin"]},
            )
            n_cmp = g.task(
                TierkreisWorkerKind.PYTKET_WORKER,
                "compile_circuit",
                inputs={"seed_ref": n_ent, "logical_2q_gates": 20},
                node_id="node_b_compile",
                metadata={"optimization": 2, "stage": "compile"},
            )
        else:
            # Semantically identical graph constructed with reversed dict keys and insertion order
            from intersect_workflow import TKRRef

            n_cmp = g.task(
                TierkreisWorkerKind.PYTKET_WORKER,
                "compile_circuit",
                inputs={
                    "logical_2q_gates": 20,
                    "seed_ref": TKRRef(node_id="node_a_entropy", port_name="output", type_name="dict"),
                },
                node_id="node_b_compile",
                metadata={"stage": "compile", "optimization": 2},
            )
            n_ent = g.task(
                TierkreisWorkerKind.QUANTINUUM_WORKER,
                "mermin_entropy",
                inputs={"ghz_visibility": 0.96, "shots_per_setting": 2048},
                node_id="node_a_entropy",
                metadata={"tags": ["pqc", "mermin"], "stage": "entropy"},
            )
        return g.finish_with_outputs(compiled=n_cmp, entropy=n_ent)

    def test_ac_b1_graph_export_contains_nodes_edges_metadata_and_workers(self) -> None:
        graph = self._make_graph()
        export_json = json.loads(graph.to_json())
        self.assertGreater(len(export_json["nodes"]), 0)
        self.assertEqual(len(export_json["nodes"]), 2)
        self.assertEqual(len(export_json["edges"]), 1)
        self.assertEqual(export_json["edges"][0]["upstream"], "node_a_entropy")
        self.assertEqual(export_json["edges"][0]["downstream"], "node_b_compile")
        self.assertEqual(export_json["nodes"][0]["worker"], "quantinuum_worker")
        self.assertIn("metadata", export_json["nodes"][0])

    def test_ac_b2_graph_round_trip_preserves_exact_sha256(self) -> None:
        graph_a = self._make_graph()
        graph_b = TierkreisGraph.from_json(graph_a.to_json())
        self.assertEqual(graph_a.sha256(), graph_b.sha256())

        # Also test reconstruction from nodes-only dictionary
        nodes_only_dict = {
            "name": graph_a.name,
            "nodes": graph_a.to_dict()["nodes"],
            "outputs": graph_a.to_dict()["outputs"],
        }
        graph_c = TierkreisGraph.from_dict(nodes_only_dict)
        self.assertEqual(graph_a.sha256(), graph_c.sha256())

    def test_ac_b3_canonical_graph_hashing_independent_of_order_and_whitespace(self) -> None:
        graph_1 = self._make_graph(reverse_insertion=False)
        graph_2 = self._make_graph(reverse_insertion=True)
        hash_a = graph_1.sha256()
        hash_b = graph_2.sha256()
        self.assertEqual(hash_a, hash_b)

        pretty_text = json.dumps(graph_1.to_dict(), indent=4)
        compact_text = json.dumps(graph_2.to_dict(), separators=(",", ":"))
        self.assertEqual(
            TierkreisGraph.from_json(pretty_text).sha256(),
            TierkreisGraph.from_json(compact_text).sha256(),
        )

        with self.assertRaises(ValueError):
            TierkreisGraph.from_dict({"invalid": True})

    def test_ac_g1_g2_g3_visualization_exports_and_plan_rendering(self) -> None:
        graph = self._make_graph()
        wf_renderer = WorkflowGraphRenderer(graph)
        mermaid_out = wf_renderer.to_mermaid()
        dot_out = wf_renderer.to_dot()
        self.assertIn("graph TD", mermaid_out)
        self.assertIn("digraph", dot_out)

        # Render from serialized dict and from MultiExperimentWorkflowPlan
        dict_renderer = WorkflowGraphRenderer(graph.to_dict())
        self.assertIn("graph TD", dict_renderer.render("mermaid"))
        plan_renderer = WorkflowGraphRenderer(build_acl_workflow_plan())
        self.assertIn("digraph", plan_renderer.render("DOT"))
        self.assertIn("@startuml", plan_renderer.render("puml"))

        with self.assertRaises(TypeError):
            WorkflowGraphRenderer(12345)
        with self.assertRaises(ValueError):
            wf_renderer.render("unsupported_format")

        adapter = TierkreisRuntimeAdapter()
        run_res = asyncio.run(adapter.run_graph(graph))
        audit_renderer = AuditChainRenderer(run_res["audit_chain"])
        self.assertGreater(audit_renderer.audit_nodes, 0)
        self.assertIn("graph TD", audit_renderer.to_mermaid())
        self.assertIn("digraph", audit_renderer.to_dot())
        with self.assertRaises(ValueError):
            audit_renderer.render("bad_fmt")


if __name__ == "__main__":
    unittest.main()
