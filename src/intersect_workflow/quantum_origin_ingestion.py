"""Quantum Origin Evidence Ingestion & Fail-Closed Verifier (Sprint 10 - Objective F / Epic F).

Imports and cryptographically verifies external or simulated Quantinuum Quantum Origin
3-qubit Mermin-M3 certification bundles:
  {
    "provider": "Quantinuum Quantum Origin",
    "job_id": "...",
    "counts": {...},       # or "raw_counts"
    "receipt": {...},
    "signature": "..."
  }

Satisfies Epic F:
- AC-F1: `validate_receipt()` fails closed (`False`) on missing `provider`, `receipt`,
  `counts` / `raw_counts`, or `signature`.
- AC-F2: Enforces `M3_lower_bound > 2.0` (`certified == True`).
- AC-F3: Verifies `receipt_hash == recomputed_hash` and canonical `raw_counts_sha256`.
"""

from __future__ import annotations

import hashlib
import hmac
import math
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

from .quantum_hardware_contracts import canonical_json_dumps, canonical_sha256_hex
from .signing_key import resolve_signing_key

MERMIN_REQUIRED_BASES = ("XXX", "XYY", "YXY", "YYX")
VALID_3BIT_OUTCOMES = frozenset(f"{i:03b}" for i in range(8))
CLASSICAL_MERMIN_BOUND = 2.0
QUANTUM_MERMIN_MAX = 4.0
# Resolved from INTERSECT_SIGNING_KEY; there is deliberately no in-tree default.
# See intersect_workflow.signing_key for why.


class QuantumOriginValidationError(ValueError):
    """Raised when Quantum Origin Mermin-M3 evidence fails closed during ingestion."""


def _parity_eigenvalue(bitstring: str) -> int:
    ones = bitstring.count("1")
    return -1 if (ones % 2 == 1) else 1


def evaluate_mermin_m3_raw_counts(
    raw_counts: Mapping[str, Any],
    *,
    confidence_z: float = 5.0,
    min_shots_per_basis: int = 64,
) -> Dict[str, Any]:
    """Evaluate 3-qubit GHZ Mermin-M3 correlators directly from raw un-postselected counts."""
    if not isinstance(raw_counts, Mapping) or not raw_counts:
        raise QuantumOriginValidationError("Missing or empty counts mapping")

    missing = [b for b in MERMIN_REQUIRED_BASES if b not in raw_counts]
    if missing:
        raise QuantumOriginValidationError(f"Missing required Mermin measurement bases: {missing}")

    extra = [k for k in raw_counts.keys() if k not in MERMIN_REQUIRED_BASES]
    if extra:
        raise QuantumOriginValidationError(f"Unexpected measurement bases in counts: {extra}")

    correlators: Dict[str, float] = {}
    variances: Dict[str, float] = {}
    shots_by_basis: Dict[str, int] = {}

    for basis in MERMIN_REQUIRED_BASES:
        basis_counts = raw_counts[basis]
        if not isinstance(basis_counts, Mapping) or not basis_counts:
            raise QuantumOriginValidationError(f"Missing counts for Mermin basis '{basis}'")

        total_shots = 0
        weighted_sum = 0
        for bitstring, count in basis_counts.items():
            if bitstring not in VALID_3BIT_OUTCOMES:
                raise QuantumOriginValidationError(
                    f"Invalid 3-qubit bitstring '{bitstring}' in basis '{basis}'"
                )
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise QuantumOriginValidationError(
                    f"Shot count for '{basis}:{bitstring}' must be a non-negative integer"
                )
            total_shots += count
            weighted_sum += _parity_eigenvalue(bitstring) * count

        if total_shots < min_shots_per_basis:
            raise QuantumOriginValidationError(
                f"Insufficient shots ({total_shots} < {min_shots_per_basis}) in basis '{basis}'"
            )

        exp_val = weighted_sum / float(total_shots)
        var_val = max(1e-12, (1.0 - exp_val * exp_val) / float(total_shots))
        correlators[basis] = exp_val
        variances[basis] = var_val
        shots_by_basis[basis] = total_shots

    m3_signed = (
        correlators["XXX"]
        - correlators["XYY"]
        - correlators["YXY"]
        - correlators["YYX"]
    )
    m3_abs = abs(m3_signed)
    std_error = math.sqrt(sum(variances.values()))
    m3_lower = m3_abs - confidence_z * std_error
    z_sigma = (m3_abs - CLASSICAL_MERMIN_BOUND) / max(1e-12, std_error)

    if m3_lower <= CLASSICAL_MERMIN_BOUND:
        certified = False
        min_entropy_rate = 0.0
    else:
        norm_v = min(1.0, max(0.0, (m3_lower - CLASSICAL_MERMIN_BOUND) / 2.0))
        p_guess = 0.5 + 0.5 * math.sqrt(max(0.0, 1.0 - norm_v * norm_v))
        min_entropy_rate = max(0.0, min(1.0, -math.log2(max(0.5, min(1.0, p_guess)))))
        certified = min_entropy_rate > 0.0

    return {
        "correlators": {k: round(v, 6) for k, v in correlators.items()},
        "shots_by_basis": shots_by_basis,
        "total_shots": sum(shots_by_basis.values()),
        "m3_signed": round(m3_signed, 6),
        "m3_raw": round(m3_abs, 6),
        "m3_std_error": round(std_error, 6),
        "m3_lower_bound": round(m3_lower, 6),
        "confidence_z": round(confidence_z, 3),
        "z_sigma_above_classical": round(z_sigma, 3),
        "certified_min_entropy_per_round": round(min_entropy_rate, 6),
        "certified": certified,
    }


@dataclass(frozen=True)
class IngestedQuantumOriginEvidence:
    """Verified, canonicalized Quantum Origin Mermin-M3 evidence record (AC-F2, AC-F3)."""

    provider: str
    job_id: Optional[str]
    evidence_class: str
    raw_counts_sha256: str
    receipt_sha256: str
    recomputed_receipt_sha256: str
    seed_sha256: str
    mermin_evaluation: Dict[str, Any]
    canonical_bundle: str

    @property
    def certified(self) -> bool:
        return bool(self.mermin_evaluation.get("certified", False))

    @property
    def m3_lower_bound(self) -> float:
        return float(self.mermin_evaluation.get("m3_lower_bound", 0.0))

    @property
    def receipt_hash(self) -> str:
        return self.receipt_sha256

    @property
    def recomputed_hash(self) -> str:
        return self.recomputed_receipt_sha256

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "job_id": self.job_id,
            "evidence_class": self.evidence_class,
            "raw_counts_sha256": self.raw_counts_sha256,
            "receipt_sha256": self.receipt_sha256,
            "recomputed_receipt_sha256": self.recomputed_receipt_sha256,
            "seed_sha256": self.seed_sha256,
            "certified": self.certified,
            "mermin_evaluation": dict(self.mermin_evaluation),
        }


class QuantumOriginEvidenceIngestor:
    """Fail-closed ingestor and bundle constructor for Quantinuum Quantum Origin evidence."""

    SUPPORTED_PROVIDERS = frozenset(
        {
            "Quantinuum Quantum Origin",
            "Quantinuum",
            "Quantinuum Selene Emulator",
        }
    )

    def __init__(self, confidence_z: float = 5.0) -> None:
        self.confidence_z = confidence_z

    @staticmethod
    def synthesize_ghz_counts(
        shots_per_setting: int = 2048,
        visibility: float = 0.96,
    ) -> Dict[str, Dict[str, int]]:
        """Generate deterministic 3-qubit GHZ Mermin measurement counts for local emulation/testing."""
        if shots_per_setting < 64:
            raise ValueError("shots_per_setting must be >= 64")
        if not (0.0 <= visibility <= 1.0):
            raise ValueError("visibility must be in [0.0, 1.0]")

        p_good = (1.0 + visibility) / 2.0
        good_total = int(round(shots_per_setting * p_good))
        bad_total = shots_per_setting - good_total

        def _split4(total: int) -> list[int]:
            base, rem = divmod(total, 4)
            return [base + (1 if i < rem else 0) for i in range(4)]

        g = _split4(good_total)
        b = _split4(bad_total)

        even_parities = ["000", "011", "101", "110"]
        odd_parities = ["001", "010", "100", "111"]

        counts: Dict[str, Dict[str, int]] = {}
        xxx_map: Dict[str, int] = {}
        for i, bitstr in enumerate(even_parities):
            xxx_map[bitstr] = g[i]
        for i, bitstr in enumerate(odd_parities):
            xxx_map[bitstr] = b[i]
        counts["XXX"] = xxx_map

        for basis in ("XYY", "YXY", "YYX"):
            b_map: Dict[str, int] = {}
            for i, bitstr in enumerate(odd_parities):
                b_map[bitstr] = g[i]
            for i, bitstr in enumerate(even_parities):
                b_map[bitstr] = b[i]
            counts[basis] = b_map

        return counts

    @classmethod
    def build_evidence_bundle(
        cls,
        raw_counts: Mapping[str, Mapping[str, int]],
        *,
        provider: str = "Quantinuum Quantum Origin",
        evidence_class: str = "SIMULATED",
        job_id: Optional[str] = None,
        seed_bytes_length: int = 64,
        confidence_z: float = 5.0,
        signing_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Construct a canonical, SHA-256 & HMAC anchored Quantum Origin evidence bundle."""
        if evidence_class == "SIMULATED" and job_id is not None:
            raise QuantumOriginValidationError(
                "SIMULATED Quantum Origin bundle must not carry a fabricated job_id"
            )
        if evidence_class == "HARDWARE" and (not job_id or not str(job_id).strip()):
            raise QuantumOriginValidationError(
                "HARDWARE Quantum Origin bundle requires a non-empty job_id"
            )

        eval_res = evaluate_mermin_m3_raw_counts(raw_counts, confidence_z=confidence_z)
        if not eval_res["certified"]:
            raise QuantumOriginValidationError(
                f"Cannot certify Quantum Origin bundle: M3_lower={eval_res['m3_lower_bound']} <= 2.0"
            )

        canonical_counts = {
            basis: {k: int(v) for k, v in sorted(raw_counts[basis].items())}
            for basis in MERMIN_REQUIRED_BASES
        }
        raw_counts_sha256 = canonical_sha256_hex(canonical_counts)

        extracted_seed = hashlib.shake_256(
            f"QUANTUM_ORIGIN_M3:{provider}:{raw_counts_sha256}".encode("utf-8")
        ).digest(seed_bytes_length)
        seed_sha256 = hashlib.sha256(extracted_seed).hexdigest()

        receipt_body: Dict[str, Any] = {
            "schema": "intersect-quantum-origin-receipt/v1",
            "provider": provider,
            "job_id": job_id,
            "evidence_class": evidence_class,
            "raw_counts_sha256": raw_counts_sha256,
            "seed_num_bytes": seed_bytes_length,
            "seed_sha256": seed_sha256,
            "m3_raw": eval_res["m3_raw"],
            "m3_lower_bound": eval_res["m3_lower_bound"],
            "confidence_z": eval_res["confidence_z"],
            "certified_min_entropy_per_round": eval_res["certified_min_entropy_per_round"],
        }
        receipt_sha256 = canonical_sha256_hex(receipt_body)
        receipt = dict(receipt_body)
        receipt["receipt_sha256"] = receipt_sha256

        sig_hex: Optional[str] = None
        if signing_key:
            sig_hex = hmac.new(
                signing_key.encode("utf-8"),
                canonical_json_dumps(receipt_body).encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            receipt["signature_hmac_sha256"] = sig_hex

        bundle: Dict[str, Any] = {
            "provider": provider,
            "job_id": job_id,
            "counts": canonical_counts,
            "raw_counts": canonical_counts,
            "receipt": receipt,
        }
        if sig_hex is not None:
            bundle["signature"] = sig_hex
        return bundle

    def ingest(
        self,
        bundle: Mapping[str, Any],
        *,
        signing_key: Optional[str] = None,
        require_signature: bool = False,
    ) -> IngestedQuantumOriginEvidence:
        """Validate and ingest an external or simulated Quantum Origin evidence payload (fail-closed)."""
        if not isinstance(bundle, Mapping):
            raise QuantumOriginValidationError("Evidence bundle must be a JSON object/dict")

        provider = bundle.get("provider")
        if not provider or not isinstance(provider, str) or provider not in self.SUPPORTED_PROVIDERS:
            raise QuantumOriginValidationError(
                f"Missing or unsupported Quantum Origin provider '{provider}'"
            )

        has_raw = "raw_counts" in bundle and bundle["raw_counts"] is not None
        has_cnt = "counts" in bundle and bundle["counts"] is not None
        if not has_raw and not has_cnt:
            raise QuantumOriginValidationError("Missing 'counts' / 'raw_counts' in Quantum Origin bundle")
        if has_raw and has_cnt:
            if canonical_json_dumps(bundle["raw_counts"]) != canonical_json_dumps(bundle["counts"]):
                raise QuantumOriginValidationError("Disagreement between 'counts' and 'raw_counts'")
        raw_counts = bundle["raw_counts"] if has_raw else bundle["counts"]
        if not isinstance(raw_counts, Mapping):
            raise QuantumOriginValidationError("'counts' must be a mapping")

        receipt = bundle.get("receipt")
        if receipt is None or not isinstance(receipt, Mapping):
            raise QuantumOriginValidationError("Missing 'receipt' in Quantum Origin bundle")

        job_id = bundle.get("job_id")
        evidence_class = str(
            receipt.get("evidence_class")
            or ("HARDWARE" if job_id else "SIMULATED")
        )
        if evidence_class not in ("SIMULATED", "HARDWARE"):
            raise QuantumOriginValidationError(f"Invalid evidence_class '{evidence_class}'")

        if evidence_class == "HARDWARE" and (not job_id or not str(job_id).strip()):
            raise QuantumOriginValidationError(
                "Missing required 'job_id' for HARDWARE Quantum Origin evidence"
            )
        if evidence_class == "SIMULATED" and job_id is not None:
            raise QuantumOriginValidationError(
                "SIMULATED Quantum Origin evidence must not carry a fabricated 'job_id'"
            )
        if "job_id" in receipt and receipt.get("job_id") != job_id:
            raise QuantumOriginValidationError(
                f"Envelope job_id ({job_id!r}) does not match receipt.job_id ({receipt.get('job_id')!r})"
            )
        if "provider" in receipt and receipt.get("provider") != provider:
            raise QuantumOriginValidationError(
                f"Envelope provider ({provider!r}) does not match receipt.provider ({receipt.get('provider')!r})"
            )

        # 1. Re-evaluate Mermin-M3 bound from raw counts (AC-F2)
        confidence_z = float(receipt.get("confidence_z", self.confidence_z))
        eval_res = evaluate_mermin_m3_raw_counts(raw_counts, confidence_z=confidence_z)
        if not eval_res["certified"] or eval_res["m3_lower_bound"] <= CLASSICAL_MERMIN_BOUND:
            raise QuantumOriginValidationError(
                f"Mermin-M3 bound verification failed: M3_lower={eval_res['m3_lower_bound']} <= {CLASSICAL_MERMIN_BOUND}"
            )

        # 2. Verify canonical SHA-256 of raw_counts
        canonical_counts = {
            basis: {k: int(v) for k, v in sorted(raw_counts[basis].items())}
            for basis in MERMIN_REQUIRED_BASES
        }
        recomputed_counts_sha = canonical_sha256_hex(canonical_counts)
        claimed_counts_sha = str(receipt.get("raw_counts_sha256", ""))
        if not claimed_counts_sha or not hmac.compare_digest(recomputed_counts_sha, claimed_counts_sha):
            raise QuantumOriginValidationError(
                "Modified Quantum Origin evidence: raw_counts_sha256 mismatch"
            )

        # 3. Verify M3 numeric claims inside receipt
        if "m3_raw" not in receipt or "m3_lower_bound" not in receipt:
            raise QuantumOriginValidationError("Receipt missing m3_raw or m3_lower_bound fields")
        if abs(float(receipt["m3_raw"]) - eval_res["m3_raw"]) > 1e-5:
            raise QuantumOriginValidationError(
                f"Tampered receipt m3_raw ({receipt['m3_raw']} != {eval_res['m3_raw']})"
            )
        if abs(float(receipt["m3_lower_bound"]) - eval_res["m3_lower_bound"]) > 1e-5:
            raise QuantumOriginValidationError(
                f"Tampered receipt m3_lower_bound ({receipt['m3_lower_bound']} != {eval_res['m3_lower_bound']})"
            )

        seed_sha256 = str(receipt.get("seed_sha256", ""))
        if len(seed_sha256) != 64:
            raise QuantumOriginValidationError("Receipt missing valid 64-hex seed_sha256")

        # 4. Verify canonical receipt_sha256 over signable body (AC-F3)
        claimed_receipt_sha = str(receipt.get("receipt_sha256", ""))
        if not claimed_receipt_sha:
            raise QuantumOriginValidationError("Receipt missing 'receipt_sha256'")

        signable_body = {
            k: v
            for k, v in receipt.items()
            if k not in ("receipt_sha256", "signature_hmac_sha256", "signature")
        }
        recomputed_receipt_sha = canonical_sha256_hex(signable_body)
        if not hmac.compare_digest(recomputed_receipt_sha, claimed_receipt_sha):
            raise QuantumOriginValidationError(
                "Modified Quantum Origin receipt: receipt_sha256 integrity check failed"
            )

        # 5. Signature verification (AC-F1)
        provided_sig = (
            bundle.get("signature")
            or receipt.get("signature_hmac_sha256")
            or receipt.get("signature")
        )
        if bundle.get("signature") and receipt.get("signature_hmac_sha256"):
            if not hmac.compare_digest(
                str(bundle["signature"]), str(receipt["signature_hmac_sha256"])
            ):
                raise QuantumOriginValidationError(
                    "Envelope signature disagrees with receipt.signature_hmac_sha256"
                )

        if require_signature and not provided_sig:
            raise QuantumOriginValidationError("Missing required 'signature' in Quantum Origin bundle")

        if signing_key is not None or provided_sig is not None:
            eff_key = resolve_signing_key(signing_key)
            if not provided_sig or not isinstance(provided_sig, str):
                raise QuantumOriginValidationError("Missing Quantum Origin HMAC signature")
            expected_sig = hmac.new(
                eff_key.encode("utf-8"),
                canonical_json_dumps(signable_body).encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(provided_sig, expected_sig):
                raise QuantumOriginValidationError(
                    "Quantum Origin receipt HMAC signature verification failed"
                )

        canonical_bundle = canonical_json_dumps(
            {
                "provider": provider,
                "job_id": job_id,
                "counts": canonical_counts,
                "raw_counts": canonical_counts,
                "receipt": dict(receipt),
                "signature": provided_sig,
            }
        )
        return IngestedQuantumOriginEvidence(
            provider=provider,
            job_id=job_id,
            evidence_class=evidence_class,
            raw_counts_sha256=recomputed_counts_sha,
            receipt_sha256=claimed_receipt_sha,
            recomputed_receipt_sha256=recomputed_receipt_sha,
            seed_sha256=seed_sha256,
            mermin_evaluation=eval_res,
            canonical_bundle=canonical_bundle,
        )

    def validate_receipt(
        self,
        bundle: Mapping[str, Any],
        *,
        signing_key: Optional[str] = None,
    ) -> bool:
        """Fail-closed boolean validator requiring provider, receipt, counts, and signature (AC-F1)."""
        try:
            self.ingest(bundle, signing_key=signing_key, require_signature=True)
            return True
        except Exception:
            return False


def validate_receipt(
    bundle: Mapping[str, Any],
    *,
    signing_key: Optional[str] = None,
) -> bool:
    """Top-level fail-closed Quantum Origin receipt validator (AC-F1)."""
    return QuantumOriginEvidenceIngestor().validate_receipt(bundle, signing_key=signing_key)
