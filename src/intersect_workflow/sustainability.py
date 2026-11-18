"""Consumables Inventory Ledger, Green Chemistry Metrics & Cost Accounting (Sprint 6).

Implements:
- ConsumableItem & LaboratoryInventoryLedger: Tracks reagent, solvent, carrier gas,
  and vial inventory levels, depletion history, and low-stock reorder alerts.
- GreenChemistryReport & GreenChemistryAccountant: Computes E-Factor, Process Mass
  Intensity (PMI), Reaction Mass Efficiency (RME %), energy/CO2e footprint, and
  USD campaign cost for any WorkflowExecutionResult.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from .models import WorkflowExecutionResult, utc_now


@dataclass
class ConsumableItem:
    """Represents a physical consumable reagent, solvent, gas, or labware item."""

    item_id: str
    name: str
    unit: str
    current_quantity: float
    reorder_threshold: float
    unit_cost_usd: float

    @property
    def low_stock(self) -> bool:
        return self.current_quantity <= self.reorder_threshold

    def to_dict(self) -> Dict[str, Any]:
        return {
            "item_id": self.item_id,
            "name": self.name,
            "unit": self.unit,
            "current_quantity": round(self.current_quantity, 3),
            "reorder_threshold": round(self.reorder_threshold, 3),
            "unit_cost_usd": round(self.unit_cost_usd, 4),
            "low_stock": self.low_stock,
        }


class LaboratoryInventoryLedger:
    """Tracks consumable stock depletion, reorder alerts, and replenishment for the ACL."""

    def __init__(self) -> None:
        self.items: Dict[str, ConsumableItem] = {}
        self.depletion_log: List[Dict[str, Any]] = []
        self._seed_default_acl_inventory()

    def _seed_default_acl_inventory(self) -> None:
        defaults = [
            ConsumableItem("precursor_feedstock_mg", "Organic Precursor Feedstock", "mg", 5000.0, 500.0, 0.08),
            ConsumableItem("pd_catalyst_mg", "Palladium Complex Catalyst", "mg", 500.0, 50.0, 1.45),
            ConsumableItem("reaction_solvent_ml", "Anhydrous THF Reaction Solvent", "mL", 1000.0, 100.0, 0.35),
            ConsumableItem("hplc_mobile_phase_ml", "HPLC Grade Acetonitrile", "mL", 2500.0, 250.0, 0.22),
            ConsumableItem("inert_n2_liters", "Ultra-High Purity Nitrogen", "L", 500.0, 50.0, 0.05),
            ConsumableItem("sample_vials_count", "Borosilicate Autosampler Vials", "count", 200.0, 20.0, 0.65),
        ]
        for item in defaults:
            self.items[item.item_id] = item

    def consume(self, item_id: str, amount: float, reason: str = "workflow_execution") -> float:
        """Deduct amount from item_id and return the USD cost of the consumed quantity."""
        if item_id not in self.items:
            raise KeyError(f"Unknown consumable item '{item_id}'")
        item = self.items[item_id]
        used = max(0.0, float(amount))
        item.current_quantity = max(0.0, item.current_quantity - used)
        cost = round(used * item.unit_cost_usd, 4)
        self.depletion_log.append(
            {
                "item_id": item_id,
                "amount": round(used, 3),
                "unit": item.unit,
                "cost_usd": cost,
                "remaining": round(item.current_quantity, 3),
                "reason": reason,
                "timestamp": utc_now().isoformat(),
            }
        )
        return cost

    def replenish(self, item_id: str, amount: float) -> ConsumableItem:
        if item_id not in self.items:
            raise KeyError(f"Unknown consumable item '{item_id}'")
        self.items[item_id].current_quantity += max(0.0, float(amount))
        return self.items[item_id]

    def low_stock_alerts(self) -> List[Dict[str, Any]]:
        return [item.to_dict() for item in self.items.values() if item.low_stock]

    def summary(self) -> Dict[str, Any]:
        return {
            "items": {k: v.to_dict() for k, v in self.items.items()},
            "low_stock_alerts": self.low_stock_alerts(),
            "depletion_events_count": len(self.depletion_log),
        }


@dataclass
class GreenChemistryReport:
    """Green chemistry sustainability, E-Factor, PMI, energy, and cost report."""

    run_id: str
    workflow_id: str
    isolated_product_mass_mg: float
    total_input_mass_mg: float
    total_waste_mass_mg: float
    e_factor: float
    process_mass_intensity_pmi: float
    reaction_mass_efficiency_pct: float
    energy_consumed_kwh: float
    carbon_footprint_kg_co2e: float
    consumables_cost_usd: float
    instrument_and_compute_cost_usd: float
    total_campaign_cost_usd: float
    sustainability_grade: str  # "A+", "A", "B", "C"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "isolated_product_mass_mg": round(self.isolated_product_mass_mg, 2),
            "total_input_mass_mg": round(self.total_input_mass_mg, 2),
            "total_waste_mass_mg": round(self.total_waste_mass_mg, 2),
            "e_factor": round(self.e_factor, 3),
            "process_mass_intensity_pmi": round(self.process_mass_intensity_pmi, 3),
            "reaction_mass_efficiency_pct": round(self.reaction_mass_efficiency_pct, 2),
            "energy_consumed_kwh": round(self.energy_consumed_kwh, 4),
            "carbon_footprint_kg_co2e": round(self.carbon_footprint_kg_co2e, 4),
            "consumables_cost_usd": round(self.consumables_cost_usd, 2),
            "instrument_and_compute_cost_usd": round(self.instrument_and_compute_cost_usd, 2),
            "total_campaign_cost_usd": round(self.total_campaign_cost_usd, 2),
            "sustainability_grade": self.sustainability_grade,
        }


class GreenChemistryAccountant:
    """Computes Green Chemistry metrics and deducts consumables for a workflow run."""

    # US grid average ~0.385 kg CO2e / kWh
    KG_CO2E_PER_KWH = 0.385

    def __init__(self, inventory: Optional[LaboratoryInventoryLedger] = None) -> None:
        self.inventory = inventory or LaboratoryInventoryLedger()

    def evaluate_workflow_run(
        self,
        result: WorkflowExecutionResult,
        run_id: Optional[str] = None,
        deduct_inventory: bool = True,
    ) -> GreenChemistryReport:
        effective_run_id = run_id or result.workflow_id
        synth = result.experiment_results.get("synthesis")
        doe_runs = max(1, len(synth.doe_iterations)) if synth and synth.doe_iterations else 1

        # Stoichiometric precursor & solvent inputs per synthesis iteration
        precursor_mg = 165.0 * doe_runs
        catalyst_mol_pct = (
            float(synth.parameters_final.get("catalyst_mol_pct", 1.5)) if synth else 1.5
        )
        catalyst_mg = round(precursor_mg * (catalyst_mol_pct / 100.0) * 2.2, 2)
        dosing_rate = (
            float(synth.parameters_final.get("dosing_rate_ml_min", 2.0)) if synth else 2.0
        )
        # Solvent mass (THF density ~889 mg/mL)
        solvent_ml = round(dosing_rate * 1.5 * doe_runs, 2)
        solvent_mass_mg = round(solvent_ml * 889.0, 2)
        hplc_solvent_ml = 6.0

        raw_batch_mg = (
            float(synth.artifacts.get("synthesized_mass_mg", 150.0)) if synth else 150.0
        )
        conversion_pct = (
            float(synth.artifacts.get("conversion_yield_pct", 90.0)) if synth else 90.0
        )
        gc_res = result.experiment_results.get("gas_chromatography")
        purity_pct = (
            float(gc_res.artifacts.get("volatile_purity_pct", 98.0)) if gc_res else 98.0
        )

        # Isolated pure product mass after conversion & purity accounting
        isolated_product_mg = max(
            1.0, raw_batch_mg * (conversion_pct / 100.0) * (purity_pct / 100.0)
        )
        total_input_mg = precursor_mg + catalyst_mg + solvent_mass_mg
        total_waste_mg = max(0.0, total_input_mg - isolated_product_mg)

        # Green Chemistry standard indices
        pmi = total_input_mg / isolated_product_mg
        e_factor = total_waste_mg / isolated_product_mg
        rme_pct = min(100.0, (isolated_product_mg / max(1.0, precursor_mg)) * 100.0)

        # Energy consumption across thermal jacket, GC oven, HPLC pump, and XRM source
        reaction_temp = (
            float(synth.parameters_final.get("reaction_temp_c", 85.0)) if synth else 85.0
        )
        thermal_kwh = doe_runs * (0.18 + max(0.0, reaction_temp - 25.0) * 0.004)
        characterization_kwh = 0.42  # GC + HPLC + XRM combined
        energy_kwh = thermal_kwh + characterization_kwh
        co2_kg = energy_kwh * self.KG_CO2E_PER_KWH

        consumables_cost = 0.0
        if deduct_inventory:
            consumables_cost += self.inventory.consume(
                "precursor_feedstock_mg", precursor_mg, reason=effective_run_id
            )
            consumables_cost += self.inventory.consume(
                "pd_catalyst_mg", catalyst_mg, reason=effective_run_id
            )
            consumables_cost += self.inventory.consume(
                "reaction_solvent_ml", solvent_ml, reason=effective_run_id
            )
            consumables_cost += self.inventory.consume(
                "hplc_mobile_phase_ml", hplc_solvent_ml, reason=effective_run_id
            )
            consumables_cost += self.inventory.consume(
                "inert_n2_liters", 4.5 * doe_runs, reason=effective_run_id
            )
            consumables_cost += self.inventory.consume(
                "sample_vials_count", 3.0, reason=effective_run_id
            )
        else:
            consumables_cost = 24.50 * doe_runs

        total_actions = sum(
            len(exp.action_records) for exp in result.experiment_results.values()
        )
        inst_cost = round(total_actions * 1.75 + energy_kwh * 0.16, 2)
        total_cost = round(consumables_cost + inst_cost, 2)

        if e_factor < 25.0 and rme_pct >= 75.0:
            grade = "A+"
        elif e_factor < 45.0:
            grade = "A"
        elif e_factor < 80.0:
            grade = "B"
        else:
            grade = "C"

        return GreenChemistryReport(
            run_id=effective_run_id,
            workflow_id=result.workflow_id,
            isolated_product_mass_mg=isolated_product_mg,
            total_input_mass_mg=total_input_mg,
            total_waste_mass_mg=total_waste_mg,
            e_factor=e_factor,
            process_mass_intensity_pmi=pmi,
            reaction_mass_efficiency_pct=rme_pct,
            energy_consumed_kwh=energy_kwh,
            carbon_footprint_kg_co2e=co2_kg,
            consumables_cost_usd=consumables_cost,
            instrument_and_compute_cost_usd=inst_cost,
            total_campaign_cost_usd=total_cost,
            sustainability_grade=grade,
        )
