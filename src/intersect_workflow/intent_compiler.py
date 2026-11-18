"""Scientific Intent-to-Workflow Compiler & Declarative DSL (Sprint 7).

Compiles natural-language scientific intent statements or structured DSL pipelines
into validated INTERSECT MultiExperimentWorkflowPlan DAGs with automatic capability
binding and mandatory safety interlock injection.

Supported DSL / Natural Language examples:
- DSL:
  "SYNTHESIZE(temp=92, catalyst=1.9, steer=True, doe_target=95.0) -> SPLIT(aliquots=3) -> PARALLEL[GC, HPLC, XRM] -> CONSOLIDATE(min_purity=96.0)"
- Natural Language:
  "Synthesize batch at 92C with catalyst 1.9 mol% using exotherm steering and DoE target yield >= 95%, split into 3 aliquots, run parallel GC, HPLC, and XRM characterization, then consolidate with min purity 96%"
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from .acl_use_case import build_acl_workflow_plan
from .models import (
    ControlStrategy,
    DependencyEdge,
    DesignOfExperimentsPolicy,
    ExperimentPlan,
    MultiExperimentWorkflowPlan,
)
from .workflow import WorkflowDAG


@dataclass
class IntentStageNode:
    """Parsed AST stage node from a scientific intent or DSL expression."""

    stage_type: str  # "SYNTHESIS", "SPLIT", "CHARACTERIZATION", "HPC", "CONSOLIDATION"
    experiment_ids: List[str]
    parallel: bool = False
    parameters: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage_type": self.stage_type,
            "experiment_ids": self.experiment_ids,
            "parallel": self.parallel,
            "parameters": dict(self.parameters),
        }


@dataclass
class CompiledIntentReport:
    """Compilation result containing the AST, synthesized workflow plan, and safety bindings."""

    raw_intent: str
    workflow_id: str
    ast_stages: List[IntentStageNode]
    execution_waves: List[List[str]]
    auto_bound_safety_interlocks: List[str]
    workflow_plan: MultiExperimentWorkflowPlan

    def to_dict(self) -> Dict[str, Any]:
        return {
            "raw_intent": self.raw_intent,
            "workflow_id": self.workflow_id,
            "ast_stages": [s.to_dict() for s in self.ast_stages],
            "execution_waves": self.execution_waves,
            "auto_bound_safety_interlocks": self.auto_bound_safety_interlocks,
            "experiments_compiled": sorted(self.workflow_plan.experiments.keys()),
        }


class IntentWorkflowCompiler:
    """Compiles natural-language or DSL scientific intents into MultiExperimentWorkflowPlans."""

    @classmethod
    def compile(
        cls,
        intent_text: str,
        workflow_id: str = "compiled_intent_workflow",
    ) -> CompiledIntentReport:
        if not intent_text or not intent_text.strip():
            raise ValueError("Intent expression cannot be empty.")

        text = intent_text.strip()
        lower = text.lower()

        # Extract numeric parameters from either DSL key=value or natural language
        temp_c = cls._extract_float(
            text, [r"temp(?:erature)?\s*=\s*([\d.]+)", r"at\s+([\d.]+)\s*°?\s*c\b"], 90.0
        )
        catalyst_pct = cls._extract_float(
            text, [r"catalyst\s*=\s*([\d.]+)", r"catalyst\s+([\d.]+)\s*(?:mol)?%?"], 1.8
        )
        doe_target = cls._extract_float(
            text,
            [
                r"doe_target\s*=\s*([\d.]+)",
                r"(?:target\s+)?yield\s*(?:>=|>|=|of)?\s*([\d.]+)\s*%?",
            ],
            0.0,
        )
        enable_doe = ("doe" in lower or "design of experiments" in lower) or (
            doe_target > 0.0
        )
        if enable_doe and doe_target <= 0.0:
            doe_target = 94.0

        use_steering = (
            "steer" in lower
            or "closed-loop" in lower
            or "exotherm" in lower
            or "steer=true" in lower
        )
        if "steer=false" in lower or "open-loop" in lower:
            use_steering = False

        num_aliquots = int(
            cls._extract_float(
                text,
                [r"aliquots\s*=\s*(\d+)", r"into\s+(\d+)\s+aliquots"],
                3.0,
            )
        )
        total_mass_mg = cls._extract_float(
            text,
            [r"mass\s*=\s*([\d.]+)", r"([\d.]+)\s*mg\b"],
            float(max(150, num_aliquots * 50)),
        )
        min_purity = cls._extract_float(
            text,
            [
                r"min_purity\s*=\s*([\d.]+)",
                r"purity\s*(?:>=|>|=|of)?\s*([\d.]+)\s*%?",
            ],
            95.0,
        )

        # Determine requested characterization modalities
        include_gc = any(
            k in lower for k in ("gc", "gas chrom", "all char")
        )
        include_hplc = any(
            k in lower for k in ("hplc", "liquid chrom", "all char")
        )
        include_xrm = any(
            k in lower for k in ("xrm", "x-ray", "xray", "microscopy", "all char")
        )
        if not (include_gc or include_hplc or include_xrm):
            include_gc = include_hplc = include_xrm = True

        include_split = (
            "split" in lower
            or "aliquot" in lower
            or sum([include_gc, include_hplc, include_xrm]) > 1
        )
        include_consolidation = (
            "consolidat" in lower
            or "converg" in lower
            or "verify" in lower
            or sum([include_gc, include_hplc, include_xrm]) > 1
        )

        # Start from the canonical ACL blueprint and customize vertices/edges
        template = build_acl_workflow_plan(enable_doe_on_synthesis=enable_doe)
        experiments: Dict[str, ExperimentPlan] = {}
        ast_stages: List[IntentStageNode] = []
        auto_safety: List[str] = []

        # 1. Synthesis stage
        synth_plan = template.experiments["synthesis"]
        synth_plan.parameters["reaction_temp_c"] = (
            75.0 if enable_doe else temp_c
        )
        synth_plan.parameters["catalyst_mol_pct"] = (
            1.0 if enable_doe else catalyst_pct
        )
        for act in synth_plan.actions:
            if "reaction_temp_c" in act.parameters:
                act.parameters["reaction_temp_c"] = synth_plan.parameters["reaction_temp_c"]
            if "catalyst_mol_pct" in act.parameters:
                act.parameters["catalyst_mol_pct"] = synth_plan.parameters["catalyst_mol_pct"]

        if not use_steering:
            synth_plan.control_strategy = ControlStrategy.EXPERIMENT_CONTROL
            synth_plan.steering_rules = []
        if enable_doe:
            synth_plan.doe_policy = DesignOfExperimentsPolicy(
                policy_id="compiled_intent_doe_policy",
                description=f"Compiled DoE policy targeting conversion_yield_pct >= {doe_target}%",
                max_iterations=3,
                objective_satisfied=lambda payload, _t=doe_target: float(
                    payload["metrics"].get("conversion_yield_pct", 0.0)
                )
                >= _t,
                propose_next_parameters=lambda it, hist, cur, _max_t=max(95.0, temp_c): {
                    "reaction_temp_c": min(_max_t, float(cur.get("reaction_temp_c", 75.0)) + 10.0),
                    "catalyst_mol_pct": min(2.0, round(float(cur.get("catalyst_mol_pct", 1.0)) + 0.5, 2)),
                },
            )

        experiments["synthesis"] = synth_plan
        for sc in synth_plan.safety_conditions:
            auto_safety.append(f"synthesis:{sc.safety_id}")
        ast_stages.append(
            IntentStageNode(
                stage_type="SYNTHESIS",
                experiment_ids=["synthesis"],
                parallel=False,
                parameters={
                    "reaction_temp_c": temp_c,
                    "catalyst_mol_pct": catalyst_pct,
                    "control_strategy": synth_plan.control_strategy.value,
                    "enable_doe": enable_doe,
                    "doe_target_yield_pct": doe_target,
                },
            )
        )

        # 2. Sample Splitting stage
        prev_stage_ids = ["synthesis"]
        dependencies: List[DependencyEdge] = []
        if include_split:
            split_plan = template.experiments["sample_splitting"]
            split_plan.parameters["num_aliquots"] = num_aliquots
            split_plan.parameters["total_mass_mg"] = total_mass_mg
            experiments["sample_splitting"] = split_plan
            dependencies.append(
                DependencyEdge(
                    upstream_id="synthesis",
                    downstream_id="sample_splitting",
                    required_artifacts={"synthesized_batch_id", "conversion_yield_pct"},
                )
            )
            prev_stage_ids = ["sample_splitting"]
            ast_stages.append(
                IntentStageNode(
                    stage_type="SPLIT",
                    experiment_ids=["sample_splitting"],
                    parallel=False,
                    parameters={"num_aliquots": num_aliquots, "total_mass_mg": total_mass_mg},
                )
            )

        # 3. Parallel Characterization stage
        char_ids: List[str] = []
        char_artifact_map = {
            "gas_chromatography": ("gc_aliquot", "volatile_purity_pct"),
            "hplc_characterization": ("hplc_aliquot", "non_volatile_purity_pct"),
            "xray_microscopy": ("xrm_aliquot", "homogeneity_index"),
        }
        selected_flags = [
            ("gas_chromatography", include_gc),
            ("hplc_characterization", include_hplc),
            ("xray_microscopy", include_xrm),
        ]
        for cid, enabled in selected_flags:
            if enabled:
                c_plan = template.experiments[cid]
                experiments[cid] = c_plan
                char_ids.append(cid)
                for sc in c_plan.safety_conditions:
                    auto_safety.append(f"{cid}:{sc.safety_id}")
                req_art = (
                    {char_artifact_map[cid][0]}
                    if include_split
                    else {"synthesized_batch_id"}
                )
                for up_id in prev_stage_ids:
                    dependencies.append(
                        DependencyEdge(
                            upstream_id=up_id,
                            downstream_id=cid,
                            required_artifacts=req_art,
                        )
                    )

        if char_ids:
            ast_stages.append(
                IntentStageNode(
                    stage_type="CHARACTERIZATION",
                    experiment_ids=char_ids,
                    parallel=(len(char_ids) > 1),
                    parameters={"modalities": char_ids},
                )
            )
            prev_stage_ids = char_ids

        # 4. Consolidation stage
        if include_consolidation and char_ids:
            cons_plan = template.experiments["quality_consolidation"]
            cons_plan.parameters["min_composite_purity_pct"] = min_purity
            # Adjust pre-condition to check only the compiled characterization outputs
            expected_outputs = {char_artifact_map[cid][1] for cid in char_ids}
            cons_plan.pre_conditions[0].evaluate = (
                lambda ctx, _req=expected_outputs: all(
                    k in ctx.get("upstream", {}).get("artifacts", {}) for k in _req
                )
            )
            experiments["quality_consolidation"] = cons_plan
            for cid in char_ids:
                dependencies.append(
                    DependencyEdge(
                        upstream_id=cid,
                        downstream_id="quality_consolidation",
                        required_artifacts={char_artifact_map[cid][1]},
                    )
                )
            ast_stages.append(
                IntentStageNode(
                    stage_type="CONSOLIDATION",
                    experiment_ids=["quality_consolidation"],
                    parallel=False,
                    parameters={"min_composite_purity_pct": min_purity},
                )
            )

        compiled_plan = MultiExperimentWorkflowPlan(
            workflow_id=workflow_id,
            name=f"Compiled Scientific Intent ({workflow_id})",
            experiments=experiments,
            dependencies=dependencies,
            pre_workflow_actions=template.pre_workflow_actions,
            post_workflow_actions=template.post_workflow_actions,
        )
        dag = WorkflowDAG(
            experiment_ids=set(compiled_plan.experiments.keys()),
            dependencies=compiled_plan.dependencies,
        )
        return CompiledIntentReport(
            raw_intent=text,
            workflow_id=workflow_id,
            ast_stages=ast_stages,
            execution_waves=dag.topological_waves(),
            auto_bound_safety_interlocks=auto_safety,
            workflow_plan=compiled_plan,
        )

    @staticmethod
    def _extract_float(text: str, patterns: List[str], default: float) -> float:
        for pat in patterns:
            m = re.search(pat, text, flags=re.IGNORECASE)
            if m:
                try:
                    return float(m.group(1))
                except ValueError:
                    continue
        return default
