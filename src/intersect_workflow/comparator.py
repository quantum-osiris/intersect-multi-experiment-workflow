"""Experiment Arm Comparator Framework (Sprint 10 - Objective E).

Formalizes multi-backend quantum experiment comparison (e.g., Quantinuum QCCD
vs. IBM Heron r2 Heavy-Hex) across 7 standardized metrics:
- Fidelity
- Circuit depth
- 2Q gate count
- Estimated runtime
- SWAP overhead
- Entropy rate
- Cost estimate
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Union

from .quantum_hardware_contracts import canonical_sha256_hex


class MetricOptimizationDirection(str, Enum):
    """Indicates whether higher or lower values are preferred for a comparator metric."""

    HIGHER_IS_BETTER = "higher_is_better"
    LOWER_IS_BETTER = "lower_is_better"


@dataclass(frozen=True)
class ExperimentArm:
    """Quantitative execution profile and provenance anchor for one experiment arm."""

    name: str
    provider: str
    backend_id: str
    fidelity: float
    circuit_depth: int
    two_qubit_gate_count: int
    estimated_runtime_sec: float
    swap_overhead_pct: float
    entropy_rate: float
    cost_estimate: float
    evidence_class: str = "SIMULATED"
    receipt_sha256: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def metric_value(self, metric_name: str) -> float:
        aliases = {
            "fidelity": self.fidelity,
            "depth": float(self.circuit_depth),
            "circuit_depth": float(self.circuit_depth),
            "2q_gate_count": float(self.two_qubit_gate_count),
            "2Q gate count": float(self.two_qubit_gate_count),
            "two_qubit_gate_count": float(self.two_qubit_gate_count),
            "runtime": self.estimated_runtime_sec,
            "estimated_runtime": self.estimated_runtime_sec,
            "estimated_runtime_sec": self.estimated_runtime_sec,
            "swap_overhead": self.swap_overhead_pct,
            "swap_overhead_pct": self.swap_overhead_pct,
            "entropy": self.entropy_rate,
            "entropy_rate": self.entropy_rate,
            "cost": self.cost_estimate,
            "cost_estimate": self.cost_estimate,
            "cost_estimate_usd": self.cost_estimate,
        }
        if metric_name not in aliases:
            raise KeyError(f"Unknown ExperimentArm metric '{metric_name}'")
        return float(aliases[metric_name])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "backend_id": self.backend_id,
            "fidelity": round(float(self.fidelity), 6),
            "circuit_depth": int(self.circuit_depth),
            "two_qubit_gate_count": int(self.two_qubit_gate_count),
            "estimated_runtime_sec": round(float(self.estimated_runtime_sec), 6),
            "swap_overhead_pct": round(float(self.swap_overhead_pct), 4),
            "entropy_rate": round(float(self.entropy_rate), 6),
            "cost_estimate": round(float(self.cost_estimate), 4),
            "evidence_class": self.evidence_class,
            "receipt_sha256": self.receipt_sha256,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def default_quantinuum_arm(cls) -> "ExperimentArm":
        return cls(
            name="Quantinuum",
            provider="Quantinuum",
            backend_id="quantinuum_helios_selene",
            fidelity=0.984319,
            circuit_depth=12,
            two_qubit_gate_count=20,
            estimated_runtime_sec=1.85,
            swap_overhead_pct=0.0,
            entropy_rate=0.61842,
            cost_estimate=18.50,
            evidence_class="SIMULATED",
            metadata={"connectivity": "QCCD_ALL_TO_ALL", "vollbrecht_werner_ef_gt_1ebit": True},
        )

    @classmethod
    def default_ibm_arm(cls) -> "ExperimentArm":
        return cls(
            name="IBM",
            provider="IBM Quantum",
            backend_id="ibm_fez",
            fidelity=0.633423,
            circuit_depth=28,
            two_qubit_gate_count=32,
            estimated_runtime_sec=0.92,
            swap_overhead_pct=37.5,
            entropy_rate=0.31250,
            cost_estimate=6.40,
            evidence_class="SIMULATED",
            metadata={"connectivity": "HEAVY_HEX", "schmidt_number_ge_3": True},
        )


@dataclass(frozen=True)
class ComparatorMetric:
    """Weighted metric specification for comparing two ExperimentArm instances."""

    name: str
    direction: MetricOptimizationDirection
    weight: float = 1.0
    unit: str = ""

    def __post_init__(self) -> None:
        if self.weight < 0.0:
            raise ValueError(f"ComparatorMetric '{self.name}' weight must be >= 0")

    def score_pair(self, val_a: float, val_b: float) -> tuple[float, float, str]:
        """Compute normalized [0, 1] utility scores for (arm_a, arm_b) and metric winner."""
        if abs(val_a - val_b) <= 1e-12:
            return 0.5, 0.5, "TIE"

        denom = max(abs(val_a), abs(val_b), 1e-12)
        if self.direction == MetricOptimizationDirection.HIGHER_IS_BETTER:
            score_a = max(0.0, val_a / denom)
            score_b = max(0.0, val_b / denom)
            metric_winner = "A" if val_a > val_b else "B"
        else:
            # Lower is better: map minimum value to 1.0 and larger value proportionally lower
            min_v = min(max(0.0, val_a), max(0.0, val_b))
            score_a = 1.0 if val_a <= min_v + 1e-12 else max(0.0, 1.0 - (val_a - min_v) / denom)
            score_b = 1.0 if val_b <= min_v + 1e-12 else max(0.0, 1.0 - (val_b - min_v) / denom)
            metric_winner = "A" if val_a < val_b else "B"
        return round(score_a, 6), round(score_b, 6), metric_winner


DEFAULT_COMPARATOR_METRICS: List[ComparatorMetric] = [
    ComparatorMetric("fidelity", MetricOptimizationDirection.HIGHER_IS_BETTER, weight=0.30, unit="probability"),
    ComparatorMetric("circuit_depth", MetricOptimizationDirection.LOWER_IS_BETTER, weight=0.10, unit="layers"),
    ComparatorMetric("two_qubit_gate_count", MetricOptimizationDirection.LOWER_IS_BETTER, weight=0.15, unit="gates"),
    ComparatorMetric("estimated_runtime_sec", MetricOptimizationDirection.LOWER_IS_BETTER, weight=0.10, unit="seconds"),
    ComparatorMetric("swap_overhead_pct", MetricOptimizationDirection.LOWER_IS_BETTER, weight=0.15, unit="percent"),
    ComparatorMetric("entropy_rate", MetricOptimizationDirection.HIGHER_IS_BETTER, weight=0.10, unit="bits/round"),
    ComparatorMetric("cost_estimate", MetricOptimizationDirection.LOWER_IS_BETTER, weight=0.10, unit="USD"),
]


class ComparisonResult(dict):
    """Dual attribute-and-dict result object satisfying Objective E & Epic E (AC-E2, AC-E3)."""

    @property
    def winner(self) -> str:
        return str(self["winner"])

    @property
    def scores(self) -> Dict[str, float]:
        return dict(self["scores"])

    @property
    def metrics(self) -> Dict[str, Any]:
        return dict(self["metrics"])

    @property
    def evidence(self) -> Dict[str, Any]:
        return dict(self["evidence"])


class ExperimentComparator:
    """Multi-criteria comparator producing auditable winner, per-metric scores, and evidence."""

    def __init__(
        self,
        metrics: Optional[Sequence[ComparatorMetric]] = None,
        arms: Optional[Sequence[ExperimentArm]] = None,
    ) -> None:
        self.metrics: List[ComparatorMetric] = list(metrics or DEFAULT_COMPARATOR_METRICS)
        if not self.metrics or sum(m.weight for m in self.metrics) <= 0.0:
            raise ValueError("ExperimentComparator requires at least one positively weighted metric")

        self.arms: Dict[str, ExperimentArm] = {
            "Quantinuum": ExperimentArm.default_quantinuum_arm(),
            "IBM": ExperimentArm.default_ibm_arm(),
        }
        if arms:
            for arm in arms:
                self.register_arm(arm)

    def register_arm(self, arm: ExperimentArm) -> None:
        self.arms[arm.name] = arm

    def _resolve_arm(self, arm_or_name: Union[str, ExperimentArm]) -> ExperimentArm:
        if isinstance(arm_or_name, ExperimentArm):
            return arm_or_name
        if arm_or_name not in self.arms:
            raise KeyError(f"Unknown ExperimentArm '{arm_or_name}' (registered: {sorted(self.arms.keys())})")
        return self.arms[arm_or_name]

    def compare(
        self,
        arm_a: Union[str, ExperimentArm] = "Quantinuum",
        arm_b: Union[str, ExperimentArm] = "IBM",
    ) -> Dict[str, Any]:
        """Compare two experiment arms across all configured metrics and emit canonical evidence."""
        resolved_a = self._resolve_arm(arm_a)
        resolved_b = self._resolve_arm(arm_b)

        total_weight = sum(m.weight for m in self.metrics)
        weighted_a = 0.0
        weighted_b = 0.0
        metrics_report: Dict[str, Any] = {}

        for m in self.metrics:
            val_a = resolved_a.metric_value(m.name)
            val_b = resolved_b.metric_value(m.name)
            s_a, s_b, m_win_tag = m.score_pair(val_a, val_b)
            norm_w = m.weight / total_weight
            weighted_a += norm_w * s_a
            weighted_b += norm_w * s_b
            if m_win_tag == "A":
                m_winner = resolved_a.name
            elif m_win_tag == "B":
                m_winner = resolved_b.name
            else:
                m_winner = "TIE"

            metrics_report[m.name] = {
                resolved_a.name: val_a,
                resolved_b.name: val_b,
                "direction": m.direction.value,
                "weight": round(m.weight, 4),
                "unit": m.unit,
                "scores": {resolved_a.name: s_a, resolved_b.name: s_b},
                "metric_winner": m_winner,
            }

        weighted_a = round(weighted_a, 6)
        weighted_b = round(weighted_b, 6)
        if abs(weighted_a - weighted_b) <= 1e-9:
            overall_winner = "TIE"
        elif weighted_a > weighted_b:
            overall_winner = resolved_a.name
        else:
            overall_winner = resolved_b.name

        evidence_body = {
            "arm_a": resolved_a.to_dict(),
            "arm_b": resolved_b.to_dict(),
            "weighted_scores": {
                resolved_a.name: weighted_a,
                resolved_b.name: weighted_b,
            },
            "nclm_telemetry": {
                "wasserstein_w2_fidelity_gap": round(
                    abs(resolved_a.fidelity - resolved_b.fidelity), 6
                ),
                "entropy_rate_delta_bits": round(
                    resolved_a.entropy_rate - resolved_b.entropy_rate, 6
                ),
            },
            "winner": overall_winner,
        }
        evidence_body["comparison_sha256"] = canonical_sha256_hex(evidence_body)

        return ComparisonResult(
            {
                "winner": overall_winner,
                "scores": {
                    resolved_a.name: weighted_a,
                    resolved_b.name: weighted_b,
                },
                "metrics": metrics_report,
                "evidence": evidence_body,
            }
        )
