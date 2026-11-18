"""Nexus Workflow & Audit Chain Graph Visualization Layer (Sprint 10 - Objective G).

Provides deterministic inspection and multi-format graph exporters:
- WorkflowGraphRenderer: Renders TierkreisGraph or MultiExperimentWorkflowPlan
  into mermaid, graphviz (DOT), plantuml, and canonical json.
- AuditChainRenderer: Renders TamperEvidentAuditChain (or serialized block lists)
  into mermaid, graphviz (DOT), plantuml, and canonical json.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Sequence, Tuple, Union

from .models import MultiExperimentWorkflowPlan
from .security import AuditLedgerBlock, TamperEvidentAuditChain


def _sanitize_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", raw_id)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"N_{cleaned}"
    return cleaned


def _escape_label(text: str) -> str:
    return text.replace('"', "'").replace("\n", " ")


class WorkflowGraphRenderer:
    """Renders Tierkreis computational graphs and INTERSECT workflow DAGs."""

    def __init__(self, graph_or_plan: Any) -> None:
        self.source = graph_or_plan
        self.workflow_name, self.nodes, self.edges = self._extract_topology(graph_or_plan)

    @staticmethod
    def _extract_topology(
        source: Any,
    ) -> Tuple[str, List[Dict[str, Any]], List[Tuple[str, str]]]:
        # Support MultiExperimentWorkflowPlan
        if isinstance(source, MultiExperimentWorkflowPlan):
            nodes: List[Dict[str, Any]] = []
            for exp_id in sorted(source.experiments.keys()):
                exp = source.experiments[exp_id]
                nodes.append(
                    {
                        "id": exp_id,
                        "label": exp.name,
                        "kind": exp.control_strategy.value,
                    }
                )
            edges = sorted((e.upstream_id, e.downstream_id) for e in source.dependencies)
            return source.workflow_id, nodes, edges

        # Support TierkreisGraph (duck-typed on .tasks / .name to avoid circular imports)
        if hasattr(source, "tasks") and hasattr(source, "name"):
            nodes = []
            edges_set: set[Tuple[str, str]] = set()
            for nid in sorted(source.tasks.keys()):
                tnode = source.tasks[nid]
                worker_val = (
                    tnode.worker.value
                    if hasattr(tnode.worker, "value")
                    else str(tnode.worker)
                )
                nodes.append(
                    {
                        "id": nid,
                        "label": f"{worker_val}:{tnode.function_name}",
                        "worker": worker_val,
                        "function": tnode.function_name,
                    }
                )
                for up_id in tnode.upstream_node_ids():
                    edges_set.add((up_id, nid))
            return str(source.name), nodes, sorted(edges_set)

        # Support serialized dict representation
        if isinstance(source, dict) and "tasks" in source:
            nodes = []
            edges_set = set()
            tasks_map = source["tasks"]
            for nid in sorted(tasks_map.keys()):
                tdata = tasks_map[nid]
                worker_val = str(tdata.get("worker", "task"))
                fn_val = str(tdata.get("function_name", nid))
                nodes.append(
                    {
                        "id": nid,
                        "label": f"{worker_val}:{fn_val}",
                        "worker": worker_val,
                        "function": fn_val,
                    }
                )
                for val in (tdata.get("inputs") or {}).values():
                    if isinstance(val, dict) and "__tkr_ref__" in val:
                        ref_node = val["__tkr_ref__"].get("node_id")
                        if ref_node and ref_node != "__inputs__":
                            edges_set.add((str(ref_node), nid))
            return str(source.get("name", "workflow")), nodes, sorted(edges_set)

        raise TypeError(
            f"Unsupported graph type '{type(source).__name__}' for WorkflowGraphRenderer"
        )

    def to_mermaid(self, direction: str = "TD") -> str:
        lines = [f"graph {direction}"]
        for node in self.nodes:
            sid = _sanitize_id(node["id"])
            lbl = _escape_label(node["label"])
            lines.append(f'{sid}["{lbl}"]')
        if self.edges:
            lines.append("")
            for u, v in self.edges:
                lines.append(f"{_sanitize_id(u)}-->{_sanitize_id(v)}")
        return "\n".join(lines)

    def to_graphviz(self) -> str:
        gname = _sanitize_id(self.workflow_name)
        lines = [f"digraph {gname} {{", "  rankdir=TB;"]
        for node in self.nodes:
            sid = _sanitize_id(node["id"])
            lbl = _escape_label(node["label"])
            lines.append(f'  {sid} [label="{lbl}", shape=box];')
        for u, v in self.edges:
            lines.append(f"  {_sanitize_id(u)} -> {_sanitize_id(v)};")
        lines.append("}")
        return "\n".join(lines)

    def to_plantuml(self) -> str:
        lines = ["@startuml"]
        for node in self.nodes:
            sid = _sanitize_id(node["id"])
            lbl = _escape_label(node["label"])
            lines.append(f'rectangle "{lbl}" as {sid}')
        for u, v in self.edges:
            lines.append(f"{_sanitize_id(u)} --> {_sanitize_id(v)}")
        lines.append("@enduml")
        return "\n".join(lines)

    def to_json(self, indent: int = 2) -> str:
        payload = {
            "workflow_name": self.workflow_name,
            "nodes": self.nodes,
            "edges": [{"upstream": u, "downstream": v} for u, v in self.edges],
        }
        return json.dumps(payload, indent=indent, sort_keys=True)

    def to_dot(self) -> str:
        """Alias for Graphviz DOT export (AC-G2)."""
        return self.to_graphviz()

    def render(self, fmt: str = "mermaid") -> str:
        key = fmt.strip().lower()
        if key == "mermaid":
            return self.to_mermaid()
        if key in ("graphviz", "dot"):
            return self.to_graphviz()
        if key in ("plantuml", "puml"):
            return self.to_plantuml()
        if key == "json":
            return self.to_json()
        raise ValueError(f"Unsupported visualization format '{fmt}'")


class AuditChainRenderer:
    """Renders Nexus / INTERSECT SHA-256 hash-chained audit ledgers."""

    def __init__(
        self,
        chain: Union[TamperEvidentAuditChain, Sequence[Union[AuditLedgerBlock, Dict[str, Any]]]],
    ) -> None:
        raw_blocks = chain.blocks if isinstance(chain, TamperEvidentAuditChain) else list(chain)
        self.blocks: List[Dict[str, Any]] = [
            b.to_dict() if isinstance(b, AuditLedgerBlock) else dict(b)
            for b in raw_blocks
        ]

    @property
    def audit_nodes(self) -> int:
        """Number of audit chain nodes rendered (AC-G3)."""
        return len(self.blocks)

    def to_mermaid(self, direction: str = "TD") -> str:
        lines = [f"graph {direction}"]
        for blk in self.blocks:
            idx = blk["index"]
            ev = _escape_label(str(blk["event_type"]))
            short_hash = str(blk["block_hash"])[:8]
            lines.append(f'B{idx}["#{idx} {ev} ({short_hash})"]')
        if len(self.blocks) > 1:
            lines.append("")
            for i in range(len(self.blocks) - 1):
                lines.append(f"B{self.blocks[i]['index']}-->B{self.blocks[i + 1]['index']}")
        return "\n".join(lines)

    def to_graphviz(self) -> str:
        lines = ["digraph NexusAuditChain {", "  rankdir=TB;"]
        for blk in self.blocks:
            idx = blk["index"]
            ev = _escape_label(str(blk["event_type"]))
            short_hash = str(blk["block_hash"])[:8]
            lines.append(f'  B{idx} [label="#{idx} {ev} [{short_hash}]", shape=record];')
        for i in range(len(self.blocks) - 1):
            lines.append(f"  B{self.blocks[i]['index']} -> B{self.blocks[i + 1]['index']};")
        lines.append("}")
        return "\n".join(lines)

    def to_plantuml(self) -> str:
        lines = ["@startuml"]
        for blk in self.blocks:
            idx = blk["index"]
            ev = _escape_label(str(blk["event_type"]))
            short_hash = str(blk["block_hash"])[:8]
            lines.append(f'card "#{idx} {ev} ({short_hash})" as B{idx}')
        for i in range(len(self.blocks) - 1):
            lines.append(f"B{self.blocks[i]['index']} --> B{self.blocks[i + 1]['index']}")
        lines.append("@enduml")
        return "\n".join(lines)

    def to_json(self, indent: int = 2) -> str:
        links = [
            {
                "from_index": self.blocks[i]["index"],
                "to_index": self.blocks[i + 1]["index"],
                "prev_hash": self.blocks[i + 1]["prev_hash"],
            }
            for i in range(len(self.blocks) - 1)
        ]
        return json.dumps(
            {
                "block_count": len(self.blocks),
                "blocks": self.blocks,
                "links": links,
            },
            indent=indent,
            sort_keys=True,
        )

    def to_dot(self) -> str:
        """Alias for Graphviz DOT export (AC-G2)."""
        return self.to_graphviz()

    def render(self, fmt: str = "mermaid") -> str:
        key = fmt.strip().lower()
        if key == "mermaid":
            return self.to_mermaid()
        if key in ("graphviz", "dot"):
            return self.to_graphviz()
        if key in ("plantuml", "puml"):
            return self.to_plantuml()
        if key == "json":
            return self.to_json()
        raise ValueError(f"Unsupported visualization format '{fmt}'")
