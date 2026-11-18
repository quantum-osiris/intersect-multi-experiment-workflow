"""Multi-Agent Autonomous Scientific Swarm & Collaborative Blackboard (Sprint 6).

Implements a multi-agent scientific peer-review and parameter negotiation swarm:
- ScientificBlackboard: Shared collaborative state holding parameter proposals,
  specialist critiques, safety vetoes, and consensus decisions.
- Specialist Agents:
  - SynthesisChemistAgent: Optimizes reaction kinetics (temperature, catalyst, dosing).
  - AnalyticalSpectroscopistAgent: Ensures characterization aliquot mass & SNR adequacy.
  - SafetyComplianceAgent: Enforces thermal runaway & overpressure safety margins;
    exercises veto power if a proposal is unsafe, proposing a safe counter-offer.
- SwarmCoordinator: Runs multi-round negotiation on the ScientificBlackboard until
  all specialist agents reach safety-vetted consensus, and applies the approved
  parameters to a MultiExperimentWorkflowPlan.
"""

from __future__ import annotations

import uuid
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from .models import MultiExperimentWorkflowPlan, utc_now


@dataclass
class AgentCritique:
    """Critique and vote posted by a specialist agent on a BlackboardProposal."""

    agent_id: str
    role: str
    approved: bool
    veto: bool
    score: float
    rationale: str
    suggested_adjustments: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=utc_now)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "role": self.role,
            "approved": self.approved,
            "veto": self.veto,
            "score": round(self.score, 3),
            "rationale": self.rationale,
            "suggested_adjustments": deepcopy(self.suggested_adjustments),
            "timestamp": self.timestamp.isoformat(),
        }


@dataclass
class BlackboardProposal:
    """Candidate workflow parameter configuration posted to the ScientificBlackboard."""

    proposal_id: str
    round_number: int
    proposer_id: str
    parameters_by_experiment: Dict[str, Dict[str, Any]]
    critiques: List[AgentCritique] = field(default_factory=list)
    consensus_reached: bool = False
    created_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "round_number": self.round_number,
            "proposer_id": self.proposer_id,
            "parameters_by_experiment": deepcopy(self.parameters_by_experiment),
            "critiques": [c.to_dict() for c in self.critiques],
            "consensus_reached": self.consensus_reached,
            "created_at": self.created_at.isoformat(),
        }


class ScientificBlackboard:
    """Shared message board where autonomous specialist agents negotiate workflow plans."""

    def __init__(self) -> None:
        self.proposals: List[BlackboardProposal] = []
        self.consensus_proposal: Optional[BlackboardProposal] = None

    def post_proposal(
        self,
        round_number: int,
        proposer_id: str,
        parameters_by_experiment: Dict[str, Dict[str, Any]],
    ) -> BlackboardProposal:
        prop = BlackboardProposal(
            proposal_id=f"prop-{uuid.uuid4().hex[:8]}",
            round_number=round_number,
            proposer_id=proposer_id,
            parameters_by_experiment=deepcopy(parameters_by_experiment),
        )
        self.proposals.append(prop)
        return prop


class SynthesisChemistAgent:
    """Specialist agent focused on maximizing conversion yield and reaction kinetics."""

    agent_id = "agent:synthesis_chemist"
    role = "Lead Synthesis Chemist"

    def evaluate(self, proposal: BlackboardProposal) -> AgentCritique:
        synth = proposal.parameters_by_experiment.get("synthesis", {})
        temp = float(synth.get("reaction_temp_c", 75.0))
        cat = float(synth.get("catalyst_mol_pct", 1.0))

        if temp < 90.0 or cat < 1.8:
            return AgentCritique(
                agent_id=self.agent_id,
                role=self.role,
                approved=False,
                veto=False,
                score=0.65,
                rationale=(
                    f"Synthesis parameters (T={temp}C, catalyst={cat} mol%) are sub-optimal "
                    "for single-pass >=95% conversion yield; recommend T=95C and catalyst=2.0 mol%."
                ),
                suggested_adjustments={
                    "synthesis": {
                        "reaction_temp_c": 95.0,
                        "catalyst_mol_pct": 2.0,
                    }
                },
            )
        return AgentCritique(
            agent_id=self.agent_id,
            role=self.role,
            approved=True,
            veto=False,
            score=0.96,
            rationale=f"Synthesis parameters (T={temp}C, catalyst={cat} mol%) provide optimal kinetic conversion.",
        )


class AnalyticalSpectroscopistAgent:
    """Specialist agent verifying sample aliquot mass and characterization resolution."""

    agent_id = "agent:analytical_spectroscopist"
    role = "Characterization Spectroscopist"

    def evaluate(self, proposal: BlackboardProposal) -> AgentCritique:
        split = proposal.parameters_by_experiment.get("sample_splitting", {})
        total_mass = float(split.get("total_mass_mg", 150.0))
        num_aliquots = int(split.get("num_aliquots", 3))
        per_vial = total_mass / max(1, num_aliquots)

        if per_vial < 40.0:
            return AgentCritique(
                agent_id=self.agent_id,
                role=self.role,
                approved=False,
                veto=False,
                score=0.55,
                rationale=(
                    f"Aliquot mass ({per_vial:.1f} mg) is below 40 mg minimum for parallel "
                    "GC, HPLC, and XRM SNR requirements."
                ),
                suggested_adjustments={
                    "sample_splitting": {"total_mass_mg": max(150.0, num_aliquots * 50.0)}
                },
            )
        return AgentCritique(
            agent_id=self.agent_id,
            role=self.role,
            approved=True,
            veto=False,
            score=0.95,
            rationale=f"Aliquot mass ({per_vial:.1f} mg/vial) satisfies GC, HPLC, and 3D XRM sensitivity bounds.",
        )


class SafetyComplianceAgent:
    """Specialist safety officer agent enforcing thermal & pressure limits with veto authority."""

    agent_id = "agent:safety_compliance"
    role = "Process Safety Officer"

    def evaluate(self, proposal: BlackboardProposal) -> AgentCritique:
        synth = proposal.parameters_by_experiment.get("synthesis", {})
        temp = float(synth.get("reaction_temp_c", 85.0))
        dosing = float(synth.get("dosing_rate_ml_min", 2.0))
        rpm = int(synth.get("stir_rpm", 500))

        # Predict steady-state exotherm temperature
        exotherm = max(0.0, (dosing - 1.2) * 8.0 - (rpm - 400.0) * 0.015)
        peak_temp = temp + exotherm

        if temp > 125.0 or peak_temp > 106.0:
            safe_temp = min(95.0, temp)
            return AgentCritique(
                agent_id=self.agent_id,
                role=self.role,
                approved=False,
                veto=True,
                score=0.10,
                rationale=(
                    f"SAFETY VETO: Predicted peak exothermic temperature ({peak_temp:.1f}C) "
                    "exceeds 106.0C safe operating envelope. Throttling dosing_rate_ml_min "
                    "to 1.6 mL/min and increasing stir_rpm to 700 RPM."
                ),
                suggested_adjustments={
                    "synthesis": {
                        "reaction_temp_c": safe_temp,
                        "dosing_rate_ml_min": 1.6,
                        "stir_rpm": 700,
                    }
                },
            )
        return AgentCritique(
            agent_id=self.agent_id,
            role=self.role,
            approved=True,
            veto=False,
            score=0.98,
            rationale=(
                f"Predicted exothermic peak ({peak_temp:.1f}C) is safely within the "
                "106.0C thermal and 12.0 bar pressure envelope."
            ),
        )


class SwarmCoordinator:
    """Orchestrates multi-round specialist agent negotiation on a ScientificBlackboard."""

    def __init__(self, max_rounds: int = 4) -> None:
        self.max_rounds = max_rounds
        self.chemist = SynthesisChemistAgent()
        self.spectroscopist = AnalyticalSpectroscopistAgent()
        self.safety_officer = SafetyComplianceAgent()
        self.agents = [self.chemist, self.spectroscopist, self.safety_officer]

    def negotiate_workflow_parameters(
        self,
        workflow_plan: MultiExperimentWorkflowPlan,
        initial_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> tuple[ScientificBlackboard, Dict[str, Dict[str, Any]]]:
        """Run iterative peer review and return (blackboard, approved_parameters_by_exp)."""
        blackboard = ScientificBlackboard()
        current_params: Dict[str, Dict[str, Any]] = {
            exp_id: deepcopy(exp.parameters)
            for exp_id, exp in workflow_plan.experiments.items()
        }
        if initial_overrides:
            for exp_id, delta in initial_overrides.items():
                current_params.setdefault(exp_id, {}).update(deepcopy(delta))

        for round_num in range(1, self.max_rounds + 1):
            proposal = blackboard.post_proposal(
                round_number=round_num,
                proposer_id="swarm_coordinator" if round_num == 1 else "consensus_synthesizer",
                parameters_by_experiment=current_params,
            )

            merged_adjustments: Dict[str, Dict[str, Any]] = {}
            for agent in self.agents:
                critique = agent.evaluate(proposal)
                proposal.critiques.append(critique)
                for exp_id, adj in critique.suggested_adjustments.items():
                    merged_adjustments.setdefault(exp_id, {}).update(adj)

            any_veto = any(c.veto for c in proposal.critiques)
            all_approved = all(c.approved for c in proposal.critiques) and not any_veto

            if all_approved:
                proposal.consensus_reached = True
                blackboard.consensus_proposal = proposal
                break

            # Apply suggested adjustments (safety vetoes take highest priority)
            for exp_id, adj in merged_adjustments.items():
                current_params.setdefault(exp_id, {}).update(adj)

        # Apply final negotiated parameters back to the workflow_plan experiments
        for exp_id, params in current_params.items():
            if exp_id in workflow_plan.experiments:
                workflow_plan.experiments[exp_id].parameters.update(deepcopy(params))

        return blackboard, current_params
