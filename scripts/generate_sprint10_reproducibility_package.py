"""Generate the Sprint 10 Reproducibility Package from a complete hybrid quantum-classical run."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from intersect_workflow import (
    AuditChainRenderer,
    ExperimentArm,
    ExperimentComparator,
    ReplayProtectionLedger,
    TierkreisGraph,
    TierkreisRuntimeAdapter,
    TierkreisWorkerKind,
    WorkflowCapsule,
    WorkflowGraphRenderer,
    verify_capsule_integrity,
)


def build_sprint10_reference_graph() -> TierkreisGraph:
    g = TierkreisGraph(name="sprint10_auditable_quantum_workflow")

    # Wave 1: Quantum Origin Mermin-M3 certified entropy seed + pytket routing
    entropy = g.task(
        TierkreisWorkerKind.QUANTINUUM_WORKER,
        "certify_mermin_m3_seed",
        inputs={
            "shots_per_setting": g.input_ref("shots_per_setting", "int"),
            "ghz_visibility": 0.965,
            "seed_bytes": 64,
        },
        node_id="mermin_entropy",
    )
    routing = g.task(
        TierkreisWorkerKind.PYTKET_WORKER,
        "compile_hierarchical_8q_tree",
        inputs={
            "logical_2q_gates": g.input_ref("logical_2q_gates", "int"),
        },
        node_id="pytket_compile",
    )

    # Wave 2: Parallel execution on Quantinuum Selene (QCCD) and IBM Heron r2 (Aer)
    quantinuum_exec = g.task(
        TierkreisWorkerKind.GUPPY_WORKER,
        "execute_quantinuum_selene_arm",
        inputs={
            "entropy_ref": entropy,
            "routing_ref": routing,
            "qccd_2q_gates": 20,
            "physical_2q_error": 0.00079,
            "shots": 4096,
        },
        node_id="quantinuum_arm",
    )
    ibm_exec = g.task(
        TierkreisWorkerKind.AER_WORKER,
        "execute_ibm_heron_arm",
        inputs={
            "entropy_ref": entropy,
            "routing_ref": routing,
            "heron_f_joint": 0.633423,
            "shots": 4096,
        },
        node_id="ibm_arm",
    )

    # Wave 3: Nexus provenance consolidation & verification
    nexus_verify = g.task(
        TierkreisWorkerKind.NEXUS_WORKER,
        "consolidate_nexus_capsule",
        inputs={
            "quantinuum": quantinuum_exec,
            "ibm": ibm_exec,
            "shots_per_setting": 4096,
            "ghz_visibility": 0.965,
            "seed_bytes": 64,
        },
        node_id="nexus_consolidate",
    )

    return g.finish_with_outputs(
        entropy=entropy,
        routing=routing,
        quantinuum=quantinuum_exec,
        ibm=ibm_exec,
        nexus=nexus_verify,
    )


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    out_dir = repo_root / "reproducibility"
    out_dir.mkdir(parents=True, exist_ok=True)

    graph = build_sprint10_reference_graph()
    inputs = {"shots_per_setting": 4096, "logical_2q_gates": 20}

    adapter = TierkreisRuntimeAdapter()
    run_res = asyncio.run(
        adapter.run_graph(graph, inputs=inputs, execution_id="sprint10-release-run-001")
    )

    capsule = WorkflowCapsule.from_run_result(
        graph=graph,
        inputs=inputs,
        run_result=run_res,
        capsule_id="capsule-sprint10-release-001",
        nonce="sprint10-release-nonce-20261118",
    )

    # Export capsule in all 3 portable formats
    json_path = out_dir / "capsule.json"
    ndjson_path = out_dir / "capsule.ndjson"
    targz_path = out_dir / "capsule.tar.gz"

    capsule.export_json(json_path)
    capsule.export_ndjson(ndjson_path)
    capsule.export_tar_gz(targz_path)

    # Export comparator report derived from executed workflow outputs
    q_out = run_res["outputs"]["quantinuum"]
    ibm_out = run_res["outputs"]["ibm"]
    ent_out = run_res["outputs"]["entropy"]
    route_out = run_res["outputs"]["routing"]

    comparator = ExperimentComparator(
        arms=[
            ExperimentArm(
                name="Quantinuum",
                provider="Quantinuum",
                backend_id=q_out["execution_receipt"]["backend_id"],
                fidelity=q_out["selene_f_joint"],
                circuit_depth=12,
                two_qubit_gate_count=route_out["qccd_2q_gates"],
                estimated_runtime_sec=q_out["execution_receipt"]["execution_duration_sec"],
                swap_overhead_pct=0.0,
                entropy_rate=ent_out["mermin_m3_certification"]["certified_min_entropy_per_round"],
                cost_estimate=18.50,
                evidence_class="SIMULATED",
                receipt_sha256=q_out["execution_receipt"]["result_sha256"],
            ),
            ExperimentArm(
                name="IBM",
                provider="IBM Quantum",
                backend_id=ibm_out["execution_receipt"]["backend_id"],
                fidelity=ibm_out["heron_f_joint"],
                circuit_depth=28,
                two_qubit_gate_count=route_out["heavy_hex_2q_gates"],
                estimated_runtime_sec=ibm_out["execution_receipt"]["execution_duration_sec"],
                swap_overhead_pct=route_out["swap_gate_reduction_pct"],
                entropy_rate=0.31250,
                cost_estimate=6.40,
                evidence_class="SIMULATED",
                receipt_sha256=ibm_out["execution_receipt"]["result_sha256"],
            ),
        ]
    )
    comp_report = comparator.compare(arm_a="Quantinuum", arm_b="IBM")
    (out_dir / "comparator_report.json").write_text(
        json.dumps(comp_report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    # Export visualizations
    wf_renderer = WorkflowGraphRenderer(graph)
    audit_renderer = AuditChainRenderer(run_res["audit_chain"])
    (out_dir / "workflow_graph.mmd").write_text(
        wf_renderer.to_mermaid() + "\n", encoding="utf-8", newline="\n"
    )
    (out_dir / "workflow_graph.dot").write_text(
        wf_renderer.to_graphviz() + "\n", encoding="utf-8", newline="\n"
    )
    (out_dir / "audit_chain.mmd").write_text(
        audit_renderer.to_mermaid() + "\n", encoding="utf-8", newline="\n"
    )

    # Verify archive integrity, security checks, and deterministic replay
    reloaded = WorkflowCapsule.from_tar_gz(targz_path)
    ledger = ReplayProtectionLedger()
    ok, err = verify_capsule_integrity(reloaded, replay_ledger=ledger)
    if not ok:
        raise RuntimeError(f"Generated capsule failed security verification: {err}")

    replay = reloaded.reproduce()
    if not replay["reproduced"]:
        raise RuntimeError(f"Generated capsule failed deterministic replay: {replay}")

    print(f"Generated & verified Sprint 10 reproducibility package at: {out_dir}")
    print(f"  graph_sha256:   {graph.sha256()}")
    print(f"  capsule_sha256: {reloaded.capsule_sha256}")
    print(f"  winner:         {comp_report['winner']} ({comp_report['scores']})")


if __name__ == "__main__":
    main()
