"""FAIR Research Object Crate (RO-Crate 1.1) Exporter & Reproducibility Verifier (Sprint 5).

Implements:
- ROCrateExporter: Packages a WorkflowExecutionResult, its blueprint, W3C PROV-O
  lineage, sample chain-of-custody, staged dataset URIs, and cryptographic ledger
  hash into a standards-compliant FAIR RO-Crate 1.1 JSON-LD metadata document.
- ReproducibilityReport & ReproducibilityVerifier: Replays a workflow against a
  fresh HardwareRegistry and verifies that execution waves, final parameters, and
  scientific artifacts match within numerical tolerance.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .federation import SampleChainOfCustodyLedger
from .hardware import HardwareRegistry
from .iri_compute import DataStagingManager
from .models import MultiExperimentWorkflowPlan, WorkflowExecutionResult
from .observability import ProvenanceGraphBuilder
from .persistence import WorkflowBlueprintSerializer
from .security import TamperEvidentAuditChain
from .workflow import MultiExperimentWorkflowController


class ROCrateExporter:
    """Exports INTERSECT workflow executions as FAIR RO-Crate 1.1 JSON-LD packages."""

    @staticmethod
    def compute_scientific_outcome_digest(result: WorkflowExecutionResult) -> str:
        """Compute a deterministic SHA-256 digest of waves, final parameters, and artifacts."""
        canonical_payload = {
            "workflow_id": result.workflow_id,
            "status": result.status.value,
            "execution_waves": result.execution_waves,
            "experiments": {
                exp_id: {
                    "control_strategy": exp_res.control_strategy.value,
                    "status": exp_res.status.value,
                    "parameters_final": exp_res.parameters_final,
                    "artifacts": exp_res.artifacts,
                }
                for exp_id, exp_res in sorted(result.experiment_results.items())
            },
        }
        raw = json.dumps(canonical_payload, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    @classmethod
    def export_ro_crate(
        cls,
        result: WorkflowExecutionResult,
        run_id: str,
        workflow_plan: Optional[MultiExperimentWorkflowPlan] = None,
        custody_ledger: Optional[SampleChainOfCustodyLedger] = None,
        staging_manager: Optional[DataStagingManager] = None,
        audit_chain: Optional[TamperEvidentAuditChain] = None,
    ) -> Dict[str, Any]:
        """Generate a FAIR RO-Crate 1.1 JSON-LD metadata document."""
        outcome_digest = cls.compute_scientific_outcome_digest(result)
        prov_doc = ProvenanceGraphBuilder.build_prov_document(result, run_id=run_id)

        graph: List[Dict[str, Any]] = [
            {
                "@id": "ro-crate-metadata.json",
                "@type": "CreativeWork",
                "conformsTo": {"@id": "https://w3id.org/ro/crate/1.1"},
                "about": {"@id": "./"},
            },
            {
                "@id": "./",
                "@type": ["Dataset", "intersect:MultiExperimentWorkflowRun"],
                "name": result.name,
                "identifier": run_id,
                "workflow_id": result.workflow_id,
                "status": result.status.value,
                "datePublished": result.completed_at.isoformat(),
                "license": "https://creativecommons.org/licenses/by/4.0/",
                "scientificOutcomeSha256": outcome_digest,
                "executionWaves": result.execution_waves,
                "hasPart": [
                    {"@id": f"#experiment-{exp_id}"}
                    for exp_id in sorted(result.experiment_results.keys())
                ]
                + [{"@id": "#w3c-prov-lineage"}],
            },
            {
                "@id": "#w3c-prov-lineage",
                "@type": "CreativeWork",
                "name": f"W3C PROV-O Scientific Lineage for {run_id}",
                "provDocument": prov_doc,
            },
        ]

        if workflow_plan is not None:
            graph.append(
                {
                    "@id": "#workflow-blueprint",
                    "@type": "SoftwareSourceCode",
                    "name": workflow_plan.name,
                    "blueprint": WorkflowBlueprintSerializer.to_dict(workflow_plan),
                }
            )

        for exp_id, exp_res in sorted(result.experiment_results.items()):
            graph.append(
                {
                    "@id": f"#experiment-{exp_id}",
                    "@type": "intersect:ExperimentExecution",
                    "name": exp_res.name,
                    "controlStrategy": exp_res.control_strategy.value,
                    "status": exp_res.status.value,
                    "parametersFinal": exp_res.parameters_final,
                    "artifacts": exp_res.artifacts,
                    "doeIterationsCount": len(exp_res.doe_iterations),
                    "steeringEventsCount": len(exp_res.steering_events),
                    "safetyEventsCount": len(exp_res.safety_events),
                }
            )

        if custody_ledger is not None:
            graph.append(
                {
                    "@id": "#sample-chain-of-custody",
                    "@type": "intersect:CustodyLedger",
                    "events": [e.to_dict() for e in custody_ledger.events],
                }
            )

        if staging_manager is not None and staging_manager.transfer_history:
            graph.append(
                {
                    "@id": "#staged-data-blobs",
                    "@type": "ItemList",
                    "itemListElement": [
                        b.to_dict() for b in staging_manager.transfer_history
                    ],
                }
            )

        if audit_chain is not None and audit_chain.blocks:
            verified, _ = audit_chain.verify_integrity()
            graph.append(
                {
                    "@id": "#cryptographic-audit-proof",
                    "@type": "intersect:TamperEvidentAuditChain",
                    "verified": verified,
                    "headBlockHash": audit_chain.blocks[-1].block_hash,
                    "blockCount": len(audit_chain.blocks),
                }
            )

        return {
            "@context": "https://w3id.org/ro/crate/1.1/context",
            "@graph": graph,
        }


@dataclass
class ReproducibilityReport:
    """Result of deterministic replay verification between a reference run and a replay run."""

    workflow_id: str
    reproducible: bool
    waves_matched: bool
    digest_matched: bool
    reference_digest: str
    replay_digest: str
    parameter_diffs: List[str] = field(default_factory=list)
    artifact_diffs: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "reproducible": self.reproducible,
            "waves_matched": self.waves_matched,
            "digest_matched": self.digest_matched,
            "reference_digest": self.reference_digest,
            "replay_digest": self.replay_digest,
            "parameter_diffs": self.parameter_diffs,
            "artifact_diffs": self.artifact_diffs,
        }


class ReproducibilityVerifier:
    """Re-executes a workflow plan on a fresh HardwareRegistry and certifies reproducibility."""

    def __init__(self, abs_tolerance: float = 1e-4) -> None:
        self.abs_tolerance = abs_tolerance

    async def verify_replay(
        self,
        workflow_plan: MultiExperimentWorkflowPlan,
        reference_result: WorkflowExecutionResult,
        registry_factory: Callable[[], HardwareRegistry],
    ) -> ReproducibilityReport:
        fresh_registry = registry_factory()
        replay_controller = MultiExperimentWorkflowController(registry=fresh_registry)
        replay_result = await replay_controller.execute_workflow(
            workflow_plan, run_id=f"replay-{workflow_plan.workflow_id}"
        )

        ref_digest = ROCrateExporter.compute_scientific_outcome_digest(reference_result)
        rep_digest = ROCrateExporter.compute_scientific_outcome_digest(replay_result)
        waves_matched = reference_result.execution_waves == replay_result.execution_waves

        param_diffs: List[str] = []
        art_diffs: List[str] = []

        for exp_id, ref_exp in reference_result.experiment_results.items():
            rep_exp = replay_result.experiment_results.get(exp_id)
            if rep_exp is None:
                art_diffs.append(f"Missing experiment '{exp_id}' in replay result.")
                continue

            for pk, pv in ref_exp.parameters_final.items():
                rv = rep_exp.parameters_final.get(pk)
                if not self._values_equal(pv, rv):
                    param_diffs.append(
                        f"{exp_id}.parameters_final.{pk}: ref={pv} vs replay={rv}"
                    )

            for ak, av in ref_exp.artifacts.items():
                if ak == "metrics":
                    continue
                rv = rep_exp.artifacts.get(ak)
                if not self._values_equal(av, rv):
                    art_diffs.append(
                        f"{exp_id}.artifacts.{ak}: ref={av} vs replay={rv}"
                    )

        reproducible = waves_matched and not param_diffs and not art_diffs
        return ReproducibilityReport(
            workflow_id=workflow_plan.workflow_id,
            reproducible=reproducible,
            waves_matched=waves_matched,
            digest_matched=(ref_digest == rep_digest),
            reference_digest=ref_digest,
            replay_digest=rep_digest,
            parameter_diffs=param_diffs,
            artifact_diffs=art_diffs,
        )

    def _values_equal(self, a: Any, b: Any) -> bool:
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return abs(float(a) - float(b)) <= self.abs_tolerance
        if isinstance(a, dict) and isinstance(b, dict):
            if set(a.keys()) != set(b.keys()):
                return False
            return all(self._values_equal(a[k], b[k]) for k in a)
        return a == b
