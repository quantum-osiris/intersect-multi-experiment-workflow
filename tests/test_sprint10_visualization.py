"""Sprint 10 Visualization Suite (TM-07): Mermaid, Graphviz DOT, PlantUML, and JSON."""

from __future__ import annotations

import json
import unittest

from intersect_workflow import (
    AuditChainRenderer,
    TamperEvidentAuditChain,
    TierkreisGraph,
    TierkreisWorkerKind,
    WorkflowGraphRenderer,
)


class TestSprint10Visualization(unittest.TestCase):
    """Dedicated TM-07 tests for WorkflowGraphRenderer and AuditChainRenderer."""

    def test_tm07_workflow_mermaid_and_dot_exports(self) -> None:
        g = TierkreisGraph(name="tm07_vis_graph")
        a = g.task(TierkreisWorkerKind.QUANTINUUM_WORKER, "entropy", node_id="A")
        b = g.task(TierkreisWorkerKind.PYTKET_WORKER, "compile", inputs={"a": a}, node_id="B")
        c = g.task(TierkreisWorkerKind.GUPPY_WORKER, "execute", inputs={"b": b}, node_id="C")
        d = g.task(TierkreisWorkerKind.NEXUS_WORKER, "verify", inputs={"c": c}, node_id="D")
        g.finish_with_outputs(out=d)

        renderer = WorkflowGraphRenderer(g)
        mmd = renderer.to_mermaid()
        dot = renderer.to_dot()
        self.assertIn("graph TD", mmd)
        self.assertIn("A-->B", mmd)
        self.assertIn("B-->C", mmd)
        self.assertIn("C-->D", mmd)
        self.assertIn("digraph", dot)
        self.assertIn("A -> B;", dot)

    def test_tm07_audit_chain_visualization_formats(self) -> None:
        chain = TamperEvidentAuditChain()
        chain.append_record("GENESIS_ENTROPY", "quantinuum", {"m3": "3.84"})
        chain.append_record("CIRCUIT_COMPILED", "pytket", {"gates": 20})
        chain.append_record("CAPSULE_SEALED", "nexus", {"ok": True})

        renderer = AuditChainRenderer(chain)
        self.assertEqual(renderer.audit_nodes, 3)
        self.assertIn("B0-->B1", renderer.to_mermaid())
        self.assertIn("B1 -> B2;", renderer.to_dot())
        self.assertIn("B0 --> B1", renderer.to_plantuml())
        parsed = json.loads(renderer.to_json())
        self.assertEqual(parsed["block_count"], 3)


if __name__ == "__main__":
    unittest.main()
