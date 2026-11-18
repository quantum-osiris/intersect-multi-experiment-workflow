"""Quantum Hardware Execution Contracts & Auditable Execution Receipts (Sprint 10 - Objective A).

Provides governed, fail-closed hardware execution contracts and canonical execution receipts
for Quantinuum (QCCD ion-trap / Helios / H2 / Selene) and IBM Quantum (Heron r2 Heavy-Hex /
ibm_fez / ibm_marrakesh / Qiskit Aer) targets.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence

from .contracts import ContractViolationError
from .models import utc_now


def canonical_json_dumps(obj: Any) -> str:
    """Serialize data deterministically (sorted keys, compact separators, no NaN/Inf)."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def canonical_sha256_hex(obj: Any) -> str:
    """Compute SHA-256 hex digest over deterministic canonical JSON."""
    return hashlib.sha256(canonical_json_dumps(obj).encode("utf-8")).hexdigest()


class QuantumProvider(str, Enum):
    """Supported quantum execution providers."""

    QUANTINUUM = "Quantinuum"
    IBM_QUANTUM = "IBM Quantum"
    SIMULATOR = "Simulator"


class QuantumTopologyKind(str, Enum):
    """Device qubit connectivity topology."""

    QCCD_ALL_TO_ALL = "QCCD_ALL_TO_ALL"
    HEAVY_HEX = "HEAVY_HEX"
    FULL_EMULATION = "FULL_EMULATION"


@dataclass
class QuantumExecutionReceipt:
    """Auditable hardware or emulator execution receipt (Objective A schema)."""

    backend_id: str
    provider: str
    native_gateset: str
    queue_duration_sec: float
    execution_duration_sec: float
    calibration_sha256: str
    shots: int
    result_sha256: str
    receipt_id: str = field(default_factory=lambda: f"qrec-{uuid.uuid4().hex[:12]}")
    execution_id: str = field(default_factory=lambda: f"qexec-{uuid.uuid4().hex[:12]}")
    nonce: str = field(default_factory=lambda: uuid.uuid4().hex)
    evidence_class: str = "SIMULATED"
    provider_job_id: Optional[str] = None
    timestamp: str = field(default_factory=lambda: utc_now().isoformat())
    signature_hmac_sha256: Optional[str] = None

    def __post_init__(self) -> None:
        if self.shots <= 0:
            raise ContractViolationError("QuantumExecutionReceipt.shots must be > 0")
        if self.queue_duration_sec < 0.0 or self.execution_duration_sec < 0.0:
            raise ContractViolationError("Receipt durations must be non-negative")
        if len(self.calibration_sha256) != 64 or len(self.result_sha256) != 64:
            raise ContractViolationError(
                "calibration_sha256 and result_sha256 must be 64-char SHA-256 hex digests"
            )
        if self.evidence_class == "SIMULATED" and self.provider_job_id is not None:
            raise ContractViolationError(
                "SIMULATED QuantumExecutionReceipt must not carry a fabricated provider_job_id"
            )
        if self.evidence_class == "HARDWARE" and not self.provider_job_id:
            raise ContractViolationError(
                "HARDWARE QuantumExecutionReceipt requires a non-empty provider_job_id"
            )

    def signable_body(self) -> Dict[str, Any]:
        """Return canonical signable dictionary (excluding signature_hmac_sha256)."""
        return {
            "receipt_id": self.receipt_id,
            "execution_id": self.execution_id,
            "nonce": self.nonce,
            "backend_id": self.backend_id,
            "provider": self.provider,
            "native_gateset": self.native_gateset,
            "queue_duration_sec": round(float(self.queue_duration_sec), 6),
            "execution_duration_sec": round(float(self.execution_duration_sec), 6),
            "calibration_sha256": self.calibration_sha256,
            "shots": int(self.shots),
            "result_sha256": self.result_sha256,
            "evidence_class": self.evidence_class,
            "provider_job_id": self.provider_job_id,
            "timestamp": self.timestamp,
        }

    def to_dict(self) -> Dict[str, Any]:
        body = self.signable_body()
        body["signature_hmac_sha256"] = self.signature_hmac_sha256
        return body

    def to_canonical_json(self) -> str:
        return canonical_json_dumps(self.to_dict())

    def sha256(self) -> str:
        return canonical_sha256_hex(self.signable_body())

    def sign(self, secret_key: str = "intersect-sos-default-hmac-key") -> "QuantumExecutionReceipt":
        payload = canonical_json_dumps(self.signable_body()).encode("utf-8")
        self.signature_hmac_sha256 = hmac.new(
            secret_key.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()
        return self

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "QuantumExecutionReceipt":
        return cls(
            receipt_id=str(data.get("receipt_id") or f"qrec-{uuid.uuid4().hex[:12]}"),
            execution_id=str(data.get("execution_id") or f"qexec-{uuid.uuid4().hex[:12]}"),
            nonce=str(data.get("nonce") or uuid.uuid4().hex),
            backend_id=str(data["backend_id"]),
            provider=str(data["provider"]),
            native_gateset=str(data["native_gateset"]),
            queue_duration_sec=float(data["queue_duration_sec"]),
            execution_duration_sec=float(data["execution_duration_sec"]),
            calibration_sha256=str(data["calibration_sha256"]),
            shots=int(data["shots"]),
            result_sha256=str(data["result_sha256"]),
            evidence_class=str(data.get("evidence_class", "SIMULATED")),
            provider_job_id=data.get("provider_job_id"),
            timestamp=str(data.get("timestamp") or utc_now().isoformat()),
            signature_hmac_sha256=data.get("signature_hmac_sha256"),
        )


@dataclass
class HardwareExecutionContract:
    """Governed hardware capability and submission contract for Quantinuum and IBM targets."""

    contract_id: str
    backend_id: str
    provider: QuantumProvider
    topology: QuantumTopologyKind
    max_qubits: int
    max_shots: int
    native_gateset: List[str]
    supports_mid_circuit_measurement: bool = True
    supports_dynamic_feedforward: bool = True
    two_qubit_error_rate: float = 0.001
    evidence_class: str = "SIMULATED"
    calibration_snapshot: Dict[str, Any] = field(default_factory=dict)

    @property
    def native_gateset_id(self) -> str:
        return ",".join(self.native_gateset)

    def calibration_sha256(self) -> str:
        snapshot = self.calibration_snapshot or {
            "backend_id": self.backend_id,
            "provider": self.provider.value,
            "topology": self.topology.value,
            "max_qubits": self.max_qubits,
            "two_qubit_error_rate": round(self.two_qubit_error_rate, 8),
        }
        return canonical_sha256_hex(snapshot)

    def validate_submission(
        self,
        *,
        num_qubits: int,
        shots: int,
        gates_used: Optional[Sequence[str]] = None,
        requires_mid_circuit: bool = False,
        requires_feedforward: bool = False,
        evidence_class: Optional[str] = None,
        provider_job_id: Optional[str] = None,
    ) -> None:
        """Fail-closed validation of circuit requirements against target hardware contract."""
        eff_evidence = evidence_class or self.evidence_class
        if num_qubits <= 0 or num_qubits > self.max_qubits:
            raise ContractViolationError(
                f"Circuit requires {num_qubits} qubits, exceeding {self.backend_id} limit [1, {self.max_qubits}]"
            )
        if shots <= 0 or shots > self.max_shots:
            raise ContractViolationError(
                f"Requested shots={shots} outside {self.backend_id} contract bounds [1, {self.max_shots}]"
            )
        if requires_mid_circuit and not self.supports_mid_circuit_measurement:
            raise ContractViolationError(
                f"Backend '{self.backend_id}' does not support mid-circuit measurement"
            )
        if requires_feedforward and not self.supports_dynamic_feedforward:
            raise ContractViolationError(
                f"Backend '{self.backend_id}' does not support dynamic feedforward"
            )
        if gates_used is not None:
            allowed = {g.lower() for g in self.native_gateset}
            unsupported = [g for g in gates_used if g.lower() not in allowed]
            if unsupported:
                raise ContractViolationError(
                    f"Unsupported non-native gates {unsupported} for backend '{self.backend_id}' "
                    f"(allowed: {self.native_gateset})"
                )
        if eff_evidence == "SIMULATED" and provider_job_id is not None:
            raise ContractViolationError(
                "SIMULATED execution contract must not carry a fabricated provider_job_id"
            )
        if eff_evidence == "HARDWARE" and not provider_job_id:
            raise ContractViolationError(
                "HARDWARE execution contract receipt requires an authoritative provider_job_id"
            )

    def issue_execution_receipt(
        self,
        *,
        num_qubits: int,
        shots: int,
        measurement_results: Dict[str, Any],
        queue_duration_sec: float = 0.0,
        execution_duration_sec: float = 0.05,
        gates_used: Optional[Sequence[str]] = None,
        requires_mid_circuit: bool = False,
        requires_feedforward: bool = False,
        evidence_class: Optional[str] = None,
        provider_job_id: Optional[str] = None,
        execution_id: Optional[str] = None,
        nonce: Optional[str] = None,
        signing_key: Optional[str] = "intersect-sos-default-hmac-key",
    ) -> QuantumExecutionReceipt:
        """Validate contract and emit a signed, SHA-256 anchored QuantumExecutionReceipt."""
        eff_evidence = evidence_class or self.evidence_class
        self.validate_submission(
            num_qubits=num_qubits,
            shots=shots,
            gates_used=gates_used,
            requires_mid_circuit=requires_mid_circuit,
            requires_feedforward=requires_feedforward,
            evidence_class=eff_evidence,
            provider_job_id=provider_job_id,
        )
        result_hash = canonical_sha256_hex(measurement_results)
        receipt = QuantumExecutionReceipt(
            backend_id=self.backend_id,
            provider=self.provider.value,
            native_gateset=self.native_gateset_id,
            queue_duration_sec=queue_duration_sec,
            execution_duration_sec=execution_duration_sec,
            calibration_sha256=self.calibration_sha256(),
            shots=shots,
            result_sha256=result_hash,
            execution_id=execution_id or f"qexec-{uuid.uuid4().hex[:12]}",
            nonce=nonce or uuid.uuid4().hex,
            evidence_class=eff_evidence,
            provider_job_id=provider_job_id,
        )
        if signing_key:
            receipt.sign(signing_key)
        return receipt

    def to_dict(self) -> Dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "backend_id": self.backend_id,
            "provider": self.provider.value,
            "topology": self.topology.value,
            "max_qubits": self.max_qubits,
            "max_shots": self.max_shots,
            "native_gateset": list(self.native_gateset),
            "supports_mid_circuit_measurement": self.supports_mid_circuit_measurement,
            "supports_dynamic_feedforward": self.supports_dynamic_feedforward,
            "two_qubit_error_rate": self.two_qubit_error_rate,
            "evidence_class": self.evidence_class,
            "calibration_sha256": self.calibration_sha256(),
        }

    @classmethod
    def quantinuum_target(
        cls,
        backend_id: str = "quantinuum_helios_selene",
        *,
        max_qubits: int = 98,
        max_shots: int = 100_000,
        two_qubit_error_rate: float = 0.00079,
        evidence_class: str = "SIMULATED",
        calibration_snapshot: Optional[Dict[str, Any]] = None,
    ) -> "HardwareExecutionContract":
        """Factory for Quantinuum QCCD ion-trap / Selene targets (RZ, PhasedX, ZZPhase, ZZMax)."""
        return cls(
            contract_id=f"contract.{backend_id}",
            backend_id=backend_id,
            provider=QuantumProvider.QUANTINUUM,
            topology=QuantumTopologyKind.QCCD_ALL_TO_ALL,
            max_qubits=max_qubits,
            max_shots=max_shots,
            native_gateset=["RZ", "PhasedX", "ZZPhase", "ZZMax", "Measure", "Reset"],
            supports_mid_circuit_measurement=True,
            supports_dynamic_feedforward=True,
            two_qubit_error_rate=two_qubit_error_rate,
            evidence_class=evidence_class,
            calibration_snapshot=calibration_snapshot
            or {
                "backend_id": backend_id,
                "architecture": "Quantinuum QCCD Ion Trap",
                "two_qubit_fidelity": round(1.0 - two_qubit_error_rate, 6),
                "all_to_all_connectivity": True,
            },
        )

    @classmethod
    def ibm_target(
        cls,
        backend_id: str = "ibm_fez",
        *,
        max_qubits: int = 156,
        max_shots: int = 200_000,
        two_qubit_error_rate: float = 0.0028,
        evidence_class: str = "SIMULATED",
        calibration_snapshot: Optional[Dict[str, Any]] = None,
    ) -> "HardwareExecutionContract":
        """Factory for IBM Heron r2 Heavy-Hex targets (rz, sx, x, cz)."""
        return cls(
            contract_id=f"contract.{backend_id}",
            backend_id=backend_id,
            provider=QuantumProvider.IBM_QUANTUM,
            topology=QuantumTopologyKind.HEAVY_HEX,
            max_qubits=max_qubits,
            max_shots=max_shots,
            native_gateset=["rz", "sx", "x", "cz", "measure", "reset"],
            supports_mid_circuit_measurement=True,
            supports_dynamic_feedforward=True,
            two_qubit_error_rate=two_qubit_error_rate,
            evidence_class=evidence_class,
            calibration_snapshot=calibration_snapshot
            or {
                "backend_id": backend_id,
                "architecture": "IBM Heron r2 Heavy-Hex",
                "median_cz_error": two_qubit_error_rate,
                "qubits": max_qubits,
            },
        )
