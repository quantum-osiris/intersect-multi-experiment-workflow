"""Automated Scientific Manuscript (Markdown/LaTeX) & Compliance Dossier Generator (Sprint 7).

Synthesizes publication-ready scientific manuscripts and regulatory compliance dossiers
from completed INTERSECT Multi-Experiment Workflow executions, including:
- Abstract & Strategic Pattern Architecture Summary
- Experimental Methods (synthesized from ExperimentPlans, ControlStrategies & Actions)
- Results & Discussion (DoE convergence table, Experiment Steering adaptations, and
  parallel GC, HPLC, and XRM characterization metrics)
- Green Chemistry & Sustainability Assessment (E-Factor, PMI, RME %, CO2e, USD cost)
- Cryptographic Provenance & FAIR Reproducibility Certificate (SHA-256 digest & PROV-O)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .diagnostics import RootCauseDiagnosis, RootCauseDiagnosticsEngine
from .fair_rocrate import ROCrateExporter
from .models import WorkflowExecutionResult, utc_now
from .observability import ProvenanceGraphBuilder
from .security import TamperEvidentAuditChain
from .sustainability import GreenChemistryAccountant, GreenChemistryReport


@dataclass
class ScientificDossier:
    """Publication-ready manuscript and compliance package for a workflow execution."""

    run_id: str
    workflow_id: str
    title: str
    scientific_outcome_sha256: str
    markdown_manuscript: str
    latex_manuscript: str
    compliance_certificate: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "title": self.title,
            "scientific_outcome_sha256": self.scientific_outcome_sha256,
            "markdown_manuscript": self.markdown_manuscript,
            "latex_manuscript": self.latex_manuscript,
            "compliance_certificate": self.compliance_certificate,
        }


class ScientificPublicationGenerator:
    """Generates Markdown/LaTeX scientific manuscripts and compliance dossiers."""

    def __init__(
        self,
        green_accountant: Optional[GreenChemistryAccountant] = None,
        diagnostics_engine: Optional[RootCauseDiagnosticsEngine] = None,
    ) -> None:
        self.green_accountant = green_accountant or GreenChemistryAccountant()
        self.diagnostics_engine = diagnostics_engine or RootCauseDiagnosticsEngine()

    def generate(
        self,
        result: WorkflowExecutionResult,
        run_id: Optional[str] = None,
        audit_chain: Optional[TamperEvidentAuditChain] = None,
    ) -> ScientificDossier:
        effective_run_id = run_id or result.workflow_id
        outcome_sha256 = ROCrateExporter.compute_scientific_outcome_digest(result)
        green = self.green_accountant.evaluate_workflow_run(
            result, run_id=effective_run_id, deduct_inventory=False
        )
        diag = self.diagnostics_engine.diagnose(result)
        prov = ProvenanceGraphBuilder.build_prov_document(result, run_id=effective_run_id)

        ledger_verified = True
        head_block_hash = "UNLINKED"
        if audit_chain is not None and audit_chain.blocks:
            ledger_verified, _ = audit_chain.verify_integrity()
            head_block_hash = audit_chain.blocks[-1].block_hash

        title = (
            f"Autonomous Multi-Experiment Synthesis and Parallel Characterization: "
            f"{result.name} ({effective_run_id})"
        )

        md = self._render_markdown(
            title=title,
            run_id=effective_run_id,
            result=result,
            green=green,
            diag=diag,
            outcome_sha256=outcome_sha256,
            head_block_hash=head_block_hash,
            prov=prov,
        )
        latex = self._render_latex(
            title=title,
            run_id=effective_run_id,
            result=result,
            green=green,
            outcome_sha256=outcome_sha256,
        )

        certificate: Dict[str, Any] = {
            "run_id": effective_run_id,
            "workflow_id": result.workflow_id,
            "status": result.status.value,
            "generated_at": utc_now().isoformat(),
            "scientific_outcome_sha256": outcome_sha256,
            "audit_ledger_verified": ledger_verified,
            "audit_head_block_hash": head_block_hash,
            "w3c_prov_entities_count": len(prov.get("entity", {})),
            "w3c_prov_activities_count": len(prov.get("activity", {})),
            "overall_system_health": diag.overall_health,
            "sustainability_grade": green.sustainability_grade,
            "e_factor": round(green.e_factor, 3),
            "process_mass_intensity_pmi": round(green.process_mass_intensity_pmi, 3),
        }

        return ScientificDossier(
            run_id=effective_run_id,
            workflow_id=result.workflow_id,
            title=title,
            scientific_outcome_sha256=outcome_sha256,
            markdown_manuscript=md,
            latex_manuscript=latex,
            compliance_certificate=certificate,
        )

    def _render_markdown(
        self,
        title: str,
        run_id: str,
        result: WorkflowExecutionResult,
        green: GreenChemistryReport,
        diag: RootCauseDiagnosis,
        outcome_sha256: str,
        head_block_hash: str,
        prov: Dict[str, Any],
    ) -> str:
        synth = result.experiment_results.get("synthesis")
        yield_val = synth.artifacts.get("conversion_yield_pct", "N/A") if synth else "N/A"
        gc = result.experiment_results.get("gas_chromatography")
        gc_purity = gc.artifacts.get("volatile_purity_pct", "N/A") if gc else "N/A"
        hplc = result.experiment_results.get("hplc_characterization")
        hplc_purity = (
            hplc.artifacts.get("non_volatile_purity_pct", "N/A") if hplc else "N/A"
        )
        xrm = result.experiment_results.get("xray_microscopy")
        xrm_homog = xrm.artifacts.get("homogeneity_index", "N/A") if xrm else "N/A"

        lines: List[str] = [
            f"# {title}",
            "",
            "## 1. Abstract",
            (
                f"This manuscript documents the automated execution of workflow `{result.workflow_id}` "
                f"(run `{run_id}`) orchestrated under the ORNL INTERSECT **Multi-Experiment Workflow** "
                f"strategic pattern across **{len(result.execution_waves)} topological DAG waves** and "
                f"**{len(result.experiment_results)} experiments**. Chemical synthesis achieved a conversion "
                f"yield of **{yield_val}%**, followed by robotic aliquot partitioning and parallel "
                f"characterization via Gas Chromatography (**{gc_purity}%** volatile purity), "
                f"High-Performance Liquid Chromatography (**{hplc_purity}%** non-volatile purity), "
                f"and 3D X-Ray Microscopy (**{xrm_homog}** homogeneity index)."
            ),
            "",
            "## 2. Experimental Methods & Strategic Pattern Architecture",
            "| Wave | Experiment ID | Strategic Pattern | Status | Actions Executed | Final Parameters |",
            "|---|---|---|---|---|---|",
        ]

        for w_idx, wave in enumerate(result.execution_waves, start=1):
            for exp_id in wave:
                exp_res = result.experiment_results.get(exp_id)
                if exp_res is None:
                    continue
                lines.append(
                    f"| Wave {w_idx} | `{exp_id}` | `{exp_res.control_strategy.value}` | "
                    f"`{exp_res.status.value}` | {len(exp_res.action_records)} | "
                    f"`{exp_res.parameters_final}` |"
                )

        if synth and synth.doe_iterations:
            lines.extend(
                [
                    "",
                    "## 3. Design of Experiments (DoE) & Closed-Loop Steering Results",
                    "| Iteration | Reaction Temp (C) | Catalyst (mol%) | Conversion Yield (%) | Objective Satisfied |",
                    "|---|---|---|---|---|",
                ]
            )
            for d in synth.doe_iterations:
                t_val = d.parameters_used.get("reaction_temp_c", "N/A")
                c_val = d.parameters_used.get("catalyst_mol_pct", "N/A")
                y_val = d.metrics_observed.get("conversion_yield_pct", "N/A")
                lines.append(
                    f"| {d.iteration} | {t_val} | {c_val} | {y_val} | `{d.objective_satisfied}` |"
                )

        lines.extend(
            [
                "",
                "## 4. Green Chemistry & Sustainability Accounting",
                "| Metric | Value | Unit |",
                "|---|---|---|",
                f"| Isolated Pure Product Mass | {green.isolated_product_mass_mg:.2f} | mg |",
                f"| E-Factor (Waste / Product) | {green.e_factor:.3f} | kg/kg |",
                f"| Process Mass Intensity (PMI) | {green.process_mass_intensity_pmi:.3f} | kg/kg |",
                f"| Reaction Mass Efficiency (RME) | {green.reaction_mass_efficiency_pct:.2f} | % |",
                f"| Energy Consumed | {green.energy_consumed_kwh:.4f} | kWh |",
                f"| Carbon Footprint | {green.carbon_footprint_kg_co2e:.4f} | kg CO2e |",
                f"| Total Campaign Cost | ${green.total_campaign_cost_usd:.2f} | USD |",
                f"| Sustainability Grade | **{green.sustainability_grade}** | Grade |",
                "",
                "## 5. W3C PROV-O Lineage & Reproducibility Certificate",
                f"- **Scientific Outcome SHA-256 Digest**: `{outcome_sha256}`",
                f"- **Tamper-Evident Ledger Head Block Hash**: `{head_block_hash}`",
                f"- **System Diagnostics Health**: `{diag.overall_health}`",
                "",
                "```mermaid",
                prov.get("mermaid_diagram", "flowchart TD"),
                "```",
            ]
        )
        return "\n".join(lines) + "\n"

    def _render_latex(
        self,
        title: str,
        run_id: str,
        result: WorkflowExecutionResult,
        green: GreenChemistryReport,
        outcome_sha256: str,
    ) -> str:
        rows: List[str] = []
        for w_idx, wave in enumerate(result.execution_waves, start=1):
            for exp_id in wave:
                exp_res = result.experiment_results.get(exp_id)
                if exp_res is None:
                    continue
                safe_exp = exp_id.replace("_", "\\_")
                safe_strat = exp_res.control_strategy.value.replace("_", "\\_")
                safe_stat = exp_res.status.value.replace("_", "\\_")
                rows.append(
                    f"Wave {w_idx} & \\texttt{{{safe_exp}}} & \\texttt{{{safe_strat}}} & "
                    f"\\texttt{{{safe_stat}}} & {len(exp_res.action_records)} \\\\"
                )
        table_body = "\n".join(rows)
        safe_title = title.replace("_", "\\_").replace("%", "\\%")
        safe_run = run_id.replace("_", "\\_")

        return (
            "\\documentclass[11pt]{article}\n"
            "\\usepackage{booktabs}\n"
            f"\\title{{{safe_title}}}\n"
            "\\author{ORNL INTERSECT Autonomous Workflow Synthesizer}\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\section{Abstract}\n"
            f"Automated execution report for run \\texttt{{{safe_run}}} across "
            f"{len(result.execution_waves)} topological DAG waves.\n"
            "\\section{Experimental Methods \\& DAG Execution}\n"
            "\\begin{tabular}{lllll}\n"
            "\\toprule\n"
            "Wave & Experiment & Strategy & Status & Actions \\\\\n"
            "\\midrule\n"
            f"{table_body}\n"
            "\\bottomrule\n"
            "\\end{tabular}\n"
            "\\section{Green Chemistry \\& Reproducibility Certificate}\n"
            f"E-Factor: {green.e_factor:.3f}, PMI: {green.process_mass_intensity_pmi:.3f}, "
            f"Grade: {green.sustainability_grade}.\\\\\n"
            f"Scientific Outcome SHA-256: \\texttt{{{outcome_sha256}}}\n"
            "\\end{document}\n"
        )
