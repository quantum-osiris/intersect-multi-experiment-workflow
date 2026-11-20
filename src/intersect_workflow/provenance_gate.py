"""Composite Provenance Release Gate (Sprint 10 - TM-09).

Executes and verifies the end-to-end Sprint 10 Definition of Done pipeline:
1. Build & canonical-hash a Tierkreis hybrid quantum-classical graph (`TM-02`).
2. Validate Quantinuum & IBM `QuantumHardwareTarget` / `HardwareExecutionContract`s (`TM-01`).
3. Execute workflow across topological waves, populating `WorkflowArtifactRegistry` (`TM-03`)
   and `TamperEvidentAuditChain`.
4. Ingest & verify Quantum Origin Mermin-M3 certified entropy receipts (`TM-06`).
5. Compare Quantinuum vs. IBM arms with `ExperimentComparator` (`TM-05`, including
   1D Wasserstein-2 and Shannon syndrome telemetry).
6. Render Mermaid & Graphviz DOT workflow/audit graphs (`TM-07`).
7. Export single-file `WorkflowCapsule` (`capsule.tar.gz`), rehydrate on a fresh instance,
   enforce `ReplayProtectionLedger` & `verify_capsule_integrity()` (`TM-04`, `TM-08`),
   and run `capsule.reproduce()` to prove lossless deterministic replay (`TM-09`).
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from .comparator import ExperimentArm, ExperimentComparator
from .quantum_hardware_contracts import QuantumHardwareTarget, canonical_sha256_hex
from .quantum_origin_ingestion import QuantumOriginEvidenceIngestor
from .security import ReplayProtectionLedger, verify_capsule_integrity
from .signing_key import resolve_signing_key
from .tierkreis_nexus_bridge import (
    TierkreisGraph,
    TierkreisRuntimeAdapter,
    TierkreisWorkerKind,
)
from .visualization import AuditChainRenderer, WorkflowGraphRenderer
from .workflow_capsule import WorkflowCapsule


class ProvenanceReleaseGate:
    """Runs the composite TM-01..TM-09 provenance & reproducibility gate."""

    def __init__(self, signing_key: Optional[str] = None) -> None:
        # Resolved eagerly so a missing key fails when the gate is constructed,
        # not part-way through a long gate run.
        self.signing_key = resolve_signing_key(signing_key)

    def build_gate_graph(self) -> TierkreisGraph:
        g = TierkreisGraph(name="tm09_composite_provenance_gate")
        ent = g.task(
            TierkreisWorkerKind.QUANTINUUM_WORKER,
            "certify_mermin_m3",
            inputs={
                "shots_per_setting": g.input_ref("shots_per_setting", "int"),
                "ghz_visibility": 0.965,
                "seed_bytes": 64,
            },
            node_id="tm_entropy",
        )
        comp = g.task(
            TierkreisWorkerKind.PYTKET_WORKER,
            "compile_8q_tree",
            inputs={"logical_2q_gates": g.input_ref("logical_2q_gates", "int")},
            node_id="tm_compile",
        )
        q_arm = g.task(
            TierkreisWorkerKind.GUPPY_WORKER,
            "run_quantinuum_selene",
            inputs={
                "entropy": ent,
                "circuit": comp,
                "qccd_2q_gates": 20,
                "physical_2q_error": 0.00079,
                "shots": 4096,
            },
            node_id="tm_quantinuum",
        )
        ibm_arm = g.task(
            TierkreisWorkerKind.AER_WORKER,
            "run_ibm_heron",
            inputs={
                "entropy": ent,
                "circuit": comp,
                "heron_f_joint": 0.633423,
                "shots": 4096,
            },
            node_id="tm_ibm",
        )
        nexus = g.task(
            TierkreisWorkerKind.NEXUS_WORKER,
            "package_nexus_provenance",
            inputs={
                "q": q_arm,
                "ibm": ibm_arm,
                "shots_per_setting": 4096,
                "ghz_visibility": 0.965,
                "seed_bytes": 64,
            },
            node_id="tm_nexus",
        )
        return g.finish_with_outputs(
            entropy=ent,
            compiled=comp,
            quantinuum=q_arm,
            ibm=ibm_arm,
            nexus=nexus,
        )

    async def execute_gate_async(
        self,
        output_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        # TM-01: Hardware target validation
        q_target = QuantumHardwareTarget.quantinuum()
        ibm_target = QuantumHardwareTarget.ibm()
        if not (q_target.validate() and ibm_target.validate()):
            raise RuntimeError("TM-01 QuantumHardwareTarget validation failed")

        # TM-02: Graph serialization round-trip
        graph_orig = self.build_gate_graph()
        graph_rehydrated = TierkreisGraph.from_json(graph_orig.to_json())
        if graph_orig.sha256() != graph_rehydrated.sha256():
            raise RuntimeError("TM-02 TierkreisGraph round-trip SHA-256 mismatch")

        # TM-03: Runtime execution & artifact registry population
        inputs = {"shots_per_setting": 4096, "logical_2q_gates": 20}
        adapter = TierkreisRuntimeAdapter(signing_key=self.signing_key)
        run_res = await adapter.run_graph(graph_rehydrated, inputs=inputs)

        # TM-06: Quantum Origin evidence ingestion check
        ingestor = QuantumOriginEvidenceIngestor()
        for bundle in run_res["entropy_receipts"]:
            ingested = ingestor.ingest(bundle, signing_key=self.signing_key)
            if not ingested.certified or ingested.m3_lower_bound <= 2.0:
                raise RuntimeError("TM-06 Mermin-M3 certification failed")

        # TM-05: ExperimentComparator evaluation
        comparator = ExperimentComparator(
            arms=[ExperimentArm.default_quantinuum_arm(), ExperimentArm.default_ibm_arm()]
        )
        comparison = comparator.compare(arm_a="Quantinuum", arm_b="IBM")

        # TM-07: Graph & audit visualization rendering
        wf_mermaid = WorkflowGraphRenderer(graph_rehydrated).to_mermaid()
        wf_dot = WorkflowGraphRenderer(graph_rehydrated).to_dot()
        audit_mermaid = AuditChainRenderer(run_res["audit_chain"]).to_mermaid()

        # TM-04 & TM-08: Capsule export, rehydration, security & anti-replay verification
        capsule = WorkflowCapsule.from_run_result(
            graph_rehydrated, inputs, run_res, signing_key=self.signing_key
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            work_dir = Path(output_dir) if output_dir is not None else Path(tmpdir)
            work_dir.mkdir(parents=True, exist_ok=True)
            tar_path = work_dir / "gate_capsule.tar.gz"
            capsule.export_tar_gz(tar_path)
            rehydrated_capsule = WorkflowCapsule.load(tar_path)

        ledger = ReplayProtectionLedger()
        sec_ok, sec_err = verify_capsule_integrity(
            rehydrated_capsule, secret_key=self.signing_key, replay_ledger=ledger
        )
        if not sec_ok:
            raise RuntimeError(f"TM-08 capsule security check failed: {sec_err}")

        # TM-09: Fresh-adapter deterministic reproduction
        replay_report = await rehydrated_capsule.reproduce_async(
            adapter=TierkreisRuntimeAdapter(signing_key=self.signing_key)
        )
        if not replay_report["reproduced"]:
            raise RuntimeError(f"TM-09 deterministic reproduction failed: {replay_report}")

        verdict_body = {
            "gate": "TM-09_COMPOSITE_PROVENANCE_GATE",
            "passed": True,
            "graph_sha256": graph_rehydrated.sha256(),
            "capsule_sha256": rehydrated_capsule.capsule_sha256,
            "artifact_count": run_res["artifact_registry"].artifact_count(),
            "audit_blocks": len(run_res["audit_chain"].blocks),
            "comparator_winner": comparison.winner,
            "mermaid_rendered": "graph TD" in wf_mermaid and "graph TD" in audit_mermaid,
            "dot_rendered": "digraph" in wf_dot,
            "reproduced": replay_report["reproduced"],
        }
        verdict_body["release_receipt_sha256"] = canonical_sha256_hex(verdict_body)
        return verdict_body
