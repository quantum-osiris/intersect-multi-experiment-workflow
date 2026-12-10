"""Quantum Hardware Execution Contracts & Auditable Execution Receipts (Sprint 10 - Epic A).

Provides governed, fail-closed hardware targets, execution contracts, and canonical
execution receipts for Quantinuum (QCCD ion-trap / Helios / H2 / Selene) and
IBM Quantum (Heron r2 Heavy-Hex / ibm_fez / ibm_marrakesh / Qiskit Aer) targets:
- QuantumHardwareTarget (AC-A1): `provider`, `backend_id`, `native_gateset`,
  `topology_type`, `supports_dynamic_circuits`, `max_shots`, and `validate() -> bool`.
- HardwareExecutionReceipt / QuantumExecutionReceipt (AC-A2, AC-A3):
  `execution_id`, `backend_id`, `provider`, `shots`, `execution_timestamp`,
  `result_sha256`, `verify_integrity() -> bool`, and deterministic `sha256()`.
- HardwareExecutionContract: Full submission gate validating circuits and issuing signed receipts.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Union

try:
    import rfc8785 as _rfc8785
except ImportError:  # pragma: no cover - pure-Python RFC 8785 fallback
    _rfc8785 = None

from .contracts import ContractViolationError
from .models import utc_now
from .signing_key import resolve_signing_key


def _utf16_sort_key(text: str) -> bytes:
    return text.encode("utf-16-be")


def _jcs_fallback_dumps(obj: Any) -> str:
    if obj is None:
        return "null"
    if isinstance(obj, bool):
        return "true" if obj else "false"
    if isinstance(obj, int):
        return str(obj)
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("Non-finite float not permitted in RFC 8785 JCS")
        if obj == 0.0:
            return "0"
        if obj.is_integer() and abs(obj) < (1 << 53):
            return str(int(obj))
        return json.dumps(obj, allow_nan=False)
    if isinstance(obj, str):
        return json.dumps(obj, ensure_ascii=False)
    if isinstance(obj, (list, tuple)):
        return "[" + ",".join(_jcs_fallback_dumps(v) for v in obj) + "]"
    if isinstance(obj, dict):
        items = []
        for k in sorted(obj.keys(), key=_utf16_sort_key):
            if not isinstance(k, str):
                raise TypeError(f"RFC 8785 object keys must be str, got {type(k).__name__}")
            items.append(json.dumps(k, ensure_ascii=False) + ":" + _jcs_fallback_dumps(obj[k]))
        return "{" + ",".join(items) + "}"
    raise TypeError(f"Unsupported type for RFC 8785 JCS serialization: {type(obj).__name__}")


def canonical_json_dumps(obj: Any) -> str:
    """Serialize data deterministically via RFC 8785 JSON Canonicalization Scheme (JCS)."""
    if _rfc8785 is not None:
        return _rfc8785.dumps(obj).decode("utf-8")
    return _jcs_fallback_dumps(obj)


def canonical_sha256_hex(obj: Any) -> str:
    """Compute SHA-256 hex digest over deterministic canonical JSON."""
    return hashlib.sha256(canonical_json_dumps(obj).encode("utf-8")).hexdigest()


def _is_valid_sha256_hex(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in value)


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
class QuantumHardwareTarget:
    """Quantum target specification satisfying Sprint 10 Epic A (AC-A1)."""

    provider: str
    backend_id: str
    native_gateset: List[str]
    topology_type: str
    supports_dynamic_circuits: bool
    max_shots: int
    max_qubits: int = 156
    two_qubit_error_rate: float = 0.001
    evidence_class: str = "SIMULATED"

    VALID_TOPOLOGIES = frozenset(
        {
            QuantumTopologyKind.QCCD_ALL_TO_ALL.value,
            QuantumTopologyKind.HEAVY_HEX.value,
            QuantumTopologyKind.FULL_EMULATION.value,
            "ALL_TO_ALL",
            "GRID",
            "LINEAR",
        }
    )

    def validate(self) -> bool:
        """Return True iff all target contract attributes satisfy hardware invariants (AC-A1)."""
        try:
            if not isinstance(self.provider, str) or not self.provider.strip():
                return False
            if not isinstance(self.backend_id, str) or not self.backend_id.strip():
                return False
            if not isinstance(self.native_gateset, (list, tuple)) or len(self.native_gateset) == 0:
                return False
            if any(not isinstance(g, str) or not g.strip() for g in self.native_gateset):
                return False
            if not isinstance(self.topology_type, str) or self.topology_type not in self.VALID_TOPOLOGIES:
                return False
            if not isinstance(self.supports_dynamic_circuits, bool):
                return False
            if isinstance(self.max_shots, bool) or not isinstance(self.max_shots, int) or self.max_shots <= 0:
                return False
            if isinstance(self.max_qubits, bool) or not isinstance(self.max_qubits, int) or self.max_qubits <= 0:
                return False
            if not (0.0 <= float(self.two_qubit_error_rate) <= 1.0):
                return False
            if self.evidence_class not in ("SIMULATED", "HARDWARE"):
                return False
            return True
        except Exception:
            return False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "backend_id": self.backend_id,
            "native_gateset": list(self.native_gateset),
            "topology_type": self.topology_type,
            "supports_dynamic_circuits": self.supports_dynamic_circuits,
            "max_shots": self.max_shots,
            "max_qubits": self.max_qubits,
            "two_qubit_error_rate": self.two_qubit_error_rate,
            "evidence_class": self.evidence_class,
        }

    @classmethod
    def quantinuum(
        cls,
        backend_id: str = "quantinuum_helios_selene",
        max_shots: int = 100_000,
        max_qubits: int = 98,
    ) -> "QuantumHardwareTarget":
        return cls(
            provider=QuantumProvider.QUANTINUUM.value,
            backend_id=backend_id,
            native_gateset=["RZ", "PhasedX", "ZZPhase", "ZZMax", "Measure", "Reset"],
            topology_type=QuantumTopologyKind.QCCD_ALL_TO_ALL.value,
            supports_dynamic_circuits=True,
            max_shots=max_shots,
            max_qubits=max_qubits,
            two_qubit_error_rate=0.00079,
        )

    @classmethod
    def ibm(
        cls,
        backend_id: str = "ibm_fez",
        max_shots: int = 200_000,
        max_qubits: int = 156,
    ) -> "QuantumHardwareTarget":
        return cls(
            provider=QuantumProvider.IBM_QUANTUM.value,
            backend_id=backend_id,
            native_gateset=["rz", "sx", "x", "cz", "measure", "reset"],
            topology_type=QuantumTopologyKind.HEAVY_HEX.value,
            supports_dynamic_circuits=True,
            max_shots=max_shots,
            max_qubits=max_qubits,
            two_qubit_error_rate=0.0028,
        )


@dataclass
class QuantumExecutionReceipt:
    """Auditable hardware or emulator execution receipt (Objective A & AC-A2 / AC-A3)."""

    backend_id: str
    provider: str
    shots: int
    result_sha256: str
    native_gateset: str = "generic"
    queue_duration_sec: float = 0.0
    execution_duration_sec: float = 0.0
    calibration_sha256: str = "0" * 64
    execution_id: str = field(default_factory=lambda: f"qexec-{uuid.uuid4().hex[:12]}")
    execution_timestamp: str = field(default_factory=lambda: utc_now().isoformat())
    receipt_id: str = ""
    nonce: str = ""
    evidence_class: str = "SIMULATED"
    provider_job_id: Optional[str] = None
    receipt_sha256: str = ""
    signature_hmac_sha256: Optional[str] = None

    def __post_init__(self) -> None:
        if isinstance(self.shots, bool) or int(self.shots) <= 0:
            raise ContractViolationError("QuantumExecutionReceipt.shots must be > 0")
        if self.queue_duration_sec < 0.0 or self.execution_duration_sec < 0.0:
            raise ContractViolationError("Receipt durations must be non-negative")
        if not _is_valid_sha256_hex(self.calibration_sha256) or not _is_valid_sha256_hex(
            self.result_sha256
        ):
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

        det_seed = f"{self.execution_id}:{self.backend_id}:{self.execution_timestamp}:{self.result_sha256}"
        if not self.receipt_id:
            self.receipt_id = "qrec-" + hashlib.sha256(det_seed.encode("utf-8")).hexdigest()[:12]
        if not self.nonce:
            self.nonce = hashlib.sha256((det_seed + ":nonce").encode("utf-8")).hexdigest()[:32]
        if not self.receipt_sha256:
            self.receipt_sha256 = self.sha256()

    @property
    def timestamp(self) -> str:
        """Alias for execution_timestamp."""
        return self.execution_timestamp

    @timestamp.setter
    def timestamp(self, value: str) -> None:
        self.execution_timestamp = value

    def deterministic_core(self) -> Dict[str, Any]:
        """Core receipt attributes used for deterministic hashing (AC-A3)."""
        return {
            "execution_id": self.execution_id,
            "backend_id": self.backend_id,
            "provider": self.provider,
            "native_gateset": self.native_gateset,
            "queue_duration_sec": round(float(self.queue_duration_sec), 6),
            "execution_duration_sec": round(float(self.execution_duration_sec), 6),
            "calibration_sha256": self.calibration_sha256.lower(),
            "shots": int(self.shots),
            "execution_timestamp": self.execution_timestamp,
            "result_sha256": self.result_sha256.lower(),
            "evidence_class": self.evidence_class,
            "provider_job_id": self.provider_job_id,
        }

    def signable_body(self) -> Dict[str, Any]:
        """Return canonical signable dictionary (excluding signature_hmac_sha256)."""
        body = self.deterministic_core()
        body["receipt_id"] = self.receipt_id
        body["nonce"] = self.nonce
        body["timestamp"] = self.execution_timestamp
        return body

    def sha256(self) -> str:
        """Compute deterministic SHA-256 hex digest of equivalent receipt fields (AC-A3)."""
        return canonical_sha256_hex(self.deterministic_core())

    def sign(self, secret_key: Optional[str] = None) -> "QuantumExecutionReceipt":
        self.receipt_sha256 = self.sha256()
        payload = canonical_json_dumps(self.signable_body()).encode("utf-8")
        self.signature_hmac_sha256 = hmac.new(
            resolve_signing_key(secret_key).encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()
        return self

    def verify_integrity(
        self,
        secret_key: Optional[str] = None,
        *,
        require_signature: bool = True,
    ) -> bool:
        """Fail-closed verification of fields, receipt hash and HMAC signature (AC-A2).

        Pass ``require_signature=False`` for a hash-only self-consistency check that
        needs no key; it does NOT establish authenticity, so leave the default in place
        whenever the result decides whether to trust a receipt's provenance. The
        signature used to be skipped silently whenever no key was supplied, so a caller
        who merely forgot to pass one still got ``True``.
        """
        try:
            if not self.execution_id or not self.backend_id or not self.provider:
                return False
            if not self.execution_timestamp or int(self.shots) <= 0:
                return False
            if self.queue_duration_sec < 0.0 or self.execution_duration_sec < 0.0:
                return False
            if not _is_valid_sha256_hex(self.result_sha256) or not _is_valid_sha256_hex(
                self.calibration_sha256
            ):
                return False
            if self.evidence_class == "SIMULATED" and self.provider_job_id is not None:
                return False
            if self.evidence_class == "HARDWARE" and not self.provider_job_id:
                return False

            recomputed = self.sha256()
            if self.receipt_sha256 and not hmac.compare_digest(recomputed, self.receipt_sha256):
                return False

            if require_signature:
                if not self.signature_hmac_sha256:
                    return False
                expected_sig = hmac.new(
                    resolve_signing_key(secret_key).encode("utf-8"),
                    canonical_json_dumps(self.signable_body()).encode("utf-8"),
                    hashlib.sha256,
                ).hexdigest()
                if not hmac.compare_digest(self.signature_hmac_sha256, expected_sig):
                    return False
            return True
        except Exception:
            return False

    def to_dict(self) -> Dict[str, Any]:
        body = self.signable_body()
        body["receipt_sha256"] = self.receipt_sha256
        body["signature_hmac_sha256"] = self.signature_hmac_sha256
        return body

    def to_canonical_json(self) -> str:
        return canonical_json_dumps(self.to_dict())

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "QuantumExecutionReceipt":
        exec_ts = str(
            data.get("execution_timestamp")
            or data.get("timestamp")
            or utc_now().isoformat()
        )
        return cls(
            receipt_id=str(data.get("receipt_id") or ""),
            execution_id=str(data.get("execution_id") or f"qexec-{uuid.uuid4().hex[:12]}"),
            nonce=str(data.get("nonce") or ""),
            backend_id=str(data["backend_id"]),
            provider=str(data["provider"]),
            native_gateset=str(data.get("native_gateset", "generic")),
            queue_duration_sec=float(data.get("queue_duration_sec", 0.0)),
            execution_duration_sec=float(data.get("execution_duration_sec", 0.0)),
            calibration_sha256=str(data.get("calibration_sha256", "0" * 64)),
            shots=int(data["shots"]),
            execution_timestamp=exec_ts,
            result_sha256=str(data["result_sha256"]),
            evidence_class=str(data.get("evidence_class", "SIMULATED")),
            provider_job_id=data.get("provider_job_id"),
            receipt_sha256=str(data.get("receipt_sha256") or ""),
            signature_hmac_sha256=data.get("signature_hmac_sha256"),
        )


# Explicit AC-A2 class alias
HardwareExecutionReceipt = QuantumExecutionReceipt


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

    def to_hardware_target(self) -> QuantumHardwareTarget:
        """Convert this execution contract into a validated QuantumHardwareTarget (AC-A1)."""
        return QuantumHardwareTarget(
            provider=self.provider.value,
            backend_id=self.backend_id,
            native_gateset=list(self.native_gateset),
            topology_type=self.topology.value,
            supports_dynamic_circuits=bool(
                self.supports_mid_circuit_measurement and self.supports_dynamic_feedforward
            ),
            max_shots=self.max_shots,
            max_qubits=self.max_qubits,
            two_qubit_error_rate=self.two_qubit_error_rate,
            evidence_class=self.evidence_class,
        )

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
        measurement_results: Union[Dict[str, Any], List[Any]],
        queue_duration_sec: float = 0.0,
        execution_duration_sec: float = 0.05,
        gates_used: Optional[Sequence[str]] = None,
        requires_mid_circuit: bool = False,
        requires_feedforward: bool = False,
        evidence_class: Optional[str] = None,
        provider_job_id: Optional[str] = None,
        execution_id: Optional[str] = None,
        execution_timestamp: Optional[str] = None,
        nonce: Optional[str] = None,
        signing_key: Optional[str] = None,
    ) -> QuantumExecutionReceipt:
        """Validate contract and emit a signed, SHA-256 anchored HardwareExecutionReceipt."""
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
            execution_timestamp=execution_timestamp or utc_now().isoformat(),
            nonce=nonce or "",
            evidence_class=eff_evidence,
            provider_job_id=provider_job_id,
        )
        receipt.sign(resolve_signing_key(signing_key))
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
