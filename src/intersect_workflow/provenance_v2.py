"""INTERSECT Dual-Signature Provenance Envelope v2 (`intersect-provenance-envelope/v2`).

Implements the OSIRIS hybrid Ed25519 + NIST FIPS 204 ML-DSA-65 provenance envelope over
RFC 8785 Canonical JSON (JCS) in unambiguous `PURE_MESSAGE` mode:
- Canonical signing preimage: `b"OSIRIS-INTERSECT-CAPSULE-V2\\x00" + rfc8785.dumps(core)`
- Explicit trust root (`TrustedKeyRegistry`); embedded keys are never trusted.
- Anti-downgrade enforcement: `v2` rejects HMAC smuggling, missing algorithms, duplicate
  algorithms, expired/revoked keys, unknown top-level fields, or non-`PURE_MESSAGE` policies.
- Immutable legacy compatibility: historical `intersect-workflow-capsule/v1` capsules are
  rejected by default and require explicit `allow_legacy_hmac_v1=True`, returning
  `LEGACY_HMAC_V1_INTEGRITY_ONLY` with a non-suppressible warning.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .quantum_hardware_contracts import canonical_json_dumps

try:
    import rfc8785 as _rfc8785
except ImportError:  # pragma: no cover
    _rfc8785 = None

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )
    from cryptography.hazmat.primitives.asymmetric.mldsa import (
        MLDSA65PrivateKey,
        MLDSA65PublicKey,
    )
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    CRYPTO_V2_AVAILABLE = True
except ImportError:  # pragma: no cover
    CRYPTO_V2_AVAILABLE = False
    InvalidSignature = Exception  # type: ignore[assignment,misc]


ENVELOPE_SCHEMA_V2 = "intersect-provenance-envelope/v2"
CAPSULE_SCHEMA_V2 = "intersect-workflow-capsule/v2"
LEGACY_CAPSULE_SCHEMA_V1 = "intersect-workflow-capsule/v1"
CANONICALIZATION_JCS = "RFC8785-JCS"
SIGNING_DOMAIN_V2 = "OSIRIS-INTERSECT-CAPSULE-V2"
POLICY_ID_V2 = "OSIRIS-HYBRID-DUAL-SIG-V2"
POLICY_MODE_REQUIRE_ALL = "REQUIRE_ALL"
SIGNATURE_MODE_PURE = "PURE_MESSAGE"
ML_DSA_STANDARD = "NIST-FIPS-204"
REQUIRED_ALGORITHMS: Tuple[str, str] = ("Ed25519", "ML-DSA-65")

VALID_EXECUTION_CLASSES = frozenset(
    {
        "CLASSICAL_SIMULATOR",
        "HARDWARE_EMULATOR",
        "PHYSICAL_QPU",
        "EDGE_MOBILE",
    }
)

ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "envelope_schema",
        "canonicalization",
        "signing_domain",
        "payload",
        "signature_policy",
        "signatures",
    }
)


class ProvenanceError(ValueError):
    """Raised when an INTERSECT provenance envelope fails fail-closed verification."""


def _parse_utc(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value.lower())


def jcs_canonical_bytes(obj: Any, *, require_rfc8785: bool = False) -> bytes:
    """Return canonical RFC 8785 UTF-8 bytes."""
    if _rfc8785 is not None:
        return bytes(_rfc8785.dumps(obj))
    if require_rfc8785:
        raise ProvenanceError("rfc8785 package is required for strict v2 provenance serialization")
    return canonical_json_dumps(obj).encode("utf-8")


def build_signing_preimage(envelope_core: Mapping[str, Any], *, require_rfc8785: bool = False) -> bytes:
    """Build exact PURE_MESSAGE signing preimage: domain || 0x00 || JCS(core)."""
    jcs_bytes = jcs_canonical_bytes(dict(envelope_core), require_rfc8785=require_rfc8785)
    return SIGNING_DOMAIN_V2.encode("ascii") + b"\x00" + jcs_bytes


@dataclass(frozen=True)
class TrustedKeyEntry:
    key_id: str
    alg: str
    pubkey_hex: str
    pubkey_fingerprint_sha256: str
    key_storage_tier: str = "OFFLINE_OPERATOR_ENCLAVE"
    hardware_backed: bool = False
    valid_from: Optional[str] = None
    valid_until: Optional[str] = None
    revoked: bool = False

    def public_bytes(self) -> bytes:
        raw = bytes.fromhex(self.pubkey_hex)
        actual_fp = hashlib.sha256(raw).hexdigest()
        if actual_fp != self.pubkey_fingerprint_sha256.lower():
            raise ProvenanceError(f"TrustedKeyEntry fingerprint mismatch for key_id={self.key_id!r}")
        return raw


class TrustedKeyRegistry:
    """Explicit immutable trust store mapping key_id -> TrustedKeyEntry."""

    def __init__(self, entries: Iterable[TrustedKeyEntry] = ()) -> None:
        self._entries: Dict[str, TrustedKeyEntry] = {}
        for entry in entries:
            if entry.key_id in self._entries:
                raise ProvenanceError(f"Duplicate trusted key_id: {entry.key_id!r}")
            # Validate fingerprint integrity on load
            _ = entry.public_bytes()
            self._entries[entry.key_id] = entry

    def get(self, key_id: str) -> Optional[TrustedKeyEntry]:
        return self._entries.get(key_id)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TrustedKeyRegistry":
        raw_entries = data.get("keys", [])
        if not isinstance(raw_entries, list):
            raise ProvenanceError("trusted_keys.json 'keys' must be a list")
        return cls(TrustedKeyEntry(**item) for item in raw_entries)


@dataclass(frozen=True)
class ProvenanceVerificationResult:
    ok: bool
    classification: str
    envelope_schema: str
    envelope_jcs_sha256: str
    verified_key_ids: Tuple[str, ...] = ()
    error: Optional[str] = None
    warning: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)


def _require_crypto_v2() -> None:
    if not CRYPTO_V2_AVAILABLE:
        raise ProvenanceError(
            "cryptography>=47.0.0 with Ed25519 and ML-DSA-65 is required for provenance v2"
        )


def export_public_key_entry(
    public_key: Any,
    *,
    key_id: str,
    alg: str,
    key_storage_tier: str = "OFFLINE_OPERATOR_ENCLAVE",
    hardware_backed: bool = False,
    valid_from: Optional[str] = None,
    valid_until: Optional[str] = None,
    revoked: bool = False,
) -> TrustedKeyEntry:
    """Serialize an Ed25519 or ML-DSA-65 public key into a TrustedKeyEntry."""
    _require_crypto_v2()
    raw = public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
    return TrustedKeyEntry(
        key_id=key_id,
        alg=alg,
        pubkey_hex=raw.hex(),
        pubkey_fingerprint_sha256=hashlib.sha256(raw).hexdigest(),
        key_storage_tier=key_storage_tier,
        hardware_backed=hardware_backed,
        valid_from=valid_from,
        valid_until=valid_until,
        revoked=revoked,
    )


def _validate_payload(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise ProvenanceError("payload must be a JSON object")
    if payload.get("capsule_schema") != CAPSULE_SCHEMA_V2:
        raise ProvenanceError(f"capsule_schema must be {CAPSULE_SCHEMA_V2!r}")
    if payload.get("execution_class") not in VALID_EXECUTION_CLASSES:
        raise ProvenanceError(f"Invalid execution_class: {payload.get('execution_class')!r}")
    nonce = payload.get("nonce")
    if not isinstance(nonce, str) or len(nonce) < 32:
        raise ProvenanceError("payload.nonce must be a string of length >= 32")
    issued = payload.get("issued_at_utc")
    if not isinstance(issued, str) or not issued.strip():
        raise ProvenanceError("payload.issued_at_utc is required")
    _parse_utc(issued)
    src = payload.get("source_revision")
    if not isinstance(src, dict) or not src.get("repo") or not src.get("commit_sha"):
        raise ProvenanceError("payload.source_revision requires repo and commit_sha")
    mref = payload.get("manifest_ref")
    if not isinstance(mref, dict) or not mref.get("manifest_path") or not _is_hex64(mref.get("manifest_sha256")):
        raise ProvenanceError("payload.manifest_ref requires manifest_path and 64-hex manifest_sha256")
    ah = payload.get("artifact_hashes")
    if not isinstance(ah, dict) or not ah:
        raise ProvenanceError("payload.artifact_hashes must be a non-empty object")
    for k, v in ah.items():
        if not _is_hex64(v):
            raise ProvenanceError(f"payload.artifact_hashes[{k!r}] must be 64-hex SHA-256")


def sign_provenance_envelope_v2(
    payload: Mapping[str, Any],
    *,
    ed25519_private_key: Any,
    ed25519_key_id: str,
    mldsa65_private_key: Any,
    mldsa65_key_id: str,
) -> Dict[str, Any]:
    """Create and dual-sign an `intersect-provenance-envelope/v2` in PURE_MESSAGE mode."""
    _require_crypto_v2()
    payload_copy = dict(payload)
    if "nonce" not in payload_copy:
        payload_copy["nonce"] = secrets.token_hex(16)
    if "issued_at_utc" not in payload_copy:
        payload_copy["issued_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _validate_payload(payload_copy)

    signature_policy: Dict[str, Any] = {
        "policy_id": POLICY_ID_V2,
        "mode": POLICY_MODE_REQUIRE_ALL,
        "signature_mode": SIGNATURE_MODE_PURE,
        "required_algorithms": list(REQUIRED_ALGORITHMS),
        "ml_dsa_standard": ML_DSA_STANDARD,
    }
    core: Dict[str, Any] = {
        "envelope_schema": ENVELOPE_SCHEMA_V2,
        "canonicalization": CANONICALIZATION_JCS,
        "signing_domain": SIGNING_DOMAIN_V2,
        "signature_policy": signature_policy,
        "payload": payload_copy,
    }
    preimage = build_signing_preimage(core, require_rfc8785=True)

    ed_pub = ed25519_private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ml_pub = mldsa65_private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ed_sig = ed25519_private_key.sign(preimage)
    ml_sig = mldsa65_private_key.sign(preimage)

    return {
        **core,
        "signatures": [
            {
                "alg": "Ed25519",
                "key_id": ed25519_key_id,
                "pubkey_fingerprint_sha256": hashlib.sha256(ed_pub).hexdigest(),
                "sig_b64": base64.b64encode(ed_sig).decode("ascii"),
            },
            {
                "alg": "ML-DSA-65",
                "key_id": mldsa65_key_id,
                "pubkey_fingerprint_sha256": hashlib.sha256(ml_pub).hexdigest(),
                "sig_b64": base64.b64encode(ml_sig).decode("ascii"),
            },
        ],
    }


def _verify_legacy_v1(
    envelope: Mapping[str, Any],
    *,
    legacy_hmac_key: Optional[str],
) -> ProvenanceVerificationResult:
    jcs_hash = hashlib.sha256(jcs_canonical_bytes(dict(envelope))).hexdigest()
    sig_hex = envelope.get("signature_hmac_sha256")
    capsule_sha = envelope.get("capsule_sha256")
    warning = (
        "LEGACY_HMAC_V1_INTEGRITY_ONLY: historical symmetric HMAC capsule does not provide "
        "asymmetric third-party authorship proof."
    )
    if not isinstance(sig_hex, str) or not isinstance(capsule_sha, str):
        return ProvenanceVerificationResult(
            ok=False,
            classification="LEGACY_HMAC_V1_INVALID",
            envelope_schema=LEGACY_CAPSULE_SCHEMA_V1,
            envelope_jcs_sha256=jcs_hash,
            error="LEGACY_V1_FIELDS_MISSING",
            warning=warning,
        )
    if legacy_hmac_key is not None:
        expected = hmac.new(
            legacy_hmac_key.encode("utf-8"),
            capsule_sha.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, sig_hex):
            return ProvenanceVerificationResult(
                ok=False,
                classification="LEGACY_HMAC_V1_INVALID",
                envelope_schema=LEGACY_CAPSULE_SCHEMA_V1,
                envelope_jcs_sha256=jcs_hash,
                error="LEGACY_V1_HMAC_MISMATCH",
                warning=warning,
            )
    return ProvenanceVerificationResult(
        ok=True,
        classification="LEGACY_HMAC_V1_INTEGRITY_ONLY",
        envelope_schema=LEGACY_CAPSULE_SCHEMA_V1,
        envelope_jcs_sha256=jcs_hash,
        warning=warning,
    )


def verify_provenance_envelope_v2(
    envelope: Mapping[str, Any],
    registry: TrustedKeyRegistry,
    *,
    now_utc: Optional[datetime] = None,
    allow_legacy_hmac_v1: bool = False,
    legacy_hmac_key: Optional[str] = None,
) -> ProvenanceVerificationResult:
    """Fail-closed verifier for `intersect-provenance-envelope/v2` with explicit v1 opt-in."""
    if not isinstance(envelope, Mapping):
        raise ProvenanceError("Envelope must be a mapping")

    # Legacy v1 detection & anti-downgrade gate
    if envelope.get("schema") == LEGACY_CAPSULE_SCHEMA_V1 and "envelope_schema" not in envelope:
        if not allow_legacy_hmac_v1:
            return ProvenanceVerificationResult(
                ok=False,
                classification="DOWNGRADE_REJECTED",
                envelope_schema=LEGACY_CAPSULE_SCHEMA_V1,
                envelope_jcs_sha256=hashlib.sha256(jcs_canonical_bytes(dict(envelope))).hexdigest(),
                error="LEGACY_V1_DISALLOWED_BY_DEFAULT",
            )
        return _verify_legacy_v1(envelope, legacy_hmac_key=legacy_hmac_key)

    _require_crypto_v2()

    extra_keys = set(envelope.keys()) - ALLOWED_TOP_LEVEL_KEYS
    if extra_keys:
        return ProvenanceVerificationResult(
            ok=False,
            classification="INVALID_V2",
            envelope_schema=str(envelope.get("envelope_schema", "")),
            envelope_jcs_sha256="",
            error=f"UNKNOWN_TOP_LEVEL_FIELDS:{','.join(sorted(extra_keys))}",
        )
    if "signature_hmac_sha256" in envelope:
        return ProvenanceVerificationResult(
            ok=False,
            classification="DOWNGRADE_REJECTED",
            envelope_schema=str(envelope.get("envelope_schema", "")),
            envelope_jcs_sha256="",
            error="HMAC_FORBIDDEN_IN_V2",
        )

    if envelope.get("envelope_schema") != ENVELOPE_SCHEMA_V2:
        return ProvenanceVerificationResult(
            ok=False,
            classification="INVALID_V2",
            envelope_schema=str(envelope.get("envelope_schema", "")),
            envelope_jcs_sha256="",
            error="UNSUPPORTED_ENVELOPE_SCHEMA",
        )
    if envelope.get("canonicalization") != CANONICALIZATION_JCS:
        return ProvenanceVerificationResult(
            ok=False,
            classification="INVALID_V2",
            envelope_schema=ENVELOPE_SCHEMA_V2,
            envelope_jcs_sha256="",
            error="UNSUPPORTED_CANONICALIZATION",
        )
    if envelope.get("signing_domain") != SIGNING_DOMAIN_V2:
        return ProvenanceVerificationResult(
            ok=False,
            classification="INVALID_V2",
            envelope_schema=ENVELOPE_SCHEMA_V2,
            envelope_jcs_sha256="",
            error="SIGNING_DOMAIN_MISMATCH",
        )

    policy = envelope.get("signature_policy")
    if (
        not isinstance(policy, Mapping)
        or policy.get("policy_id") != POLICY_ID_V2
        or policy.get("mode") != POLICY_MODE_REQUIRE_ALL
        or policy.get("signature_mode") != SIGNATURE_MODE_PURE
        or policy.get("ml_dsa_standard") != ML_DSA_STANDARD
        or list(policy.get("required_algorithms") or []) != list(REQUIRED_ALGORITHMS)
    ):
        return ProvenanceVerificationResult(
            ok=False,
            classification="INVALID_V2",
            envelope_schema=ENVELOPE_SCHEMA_V2,
            envelope_jcs_sha256="",
            error="SIGNATURE_POLICY_MISMATCH",
        )

    payload = envelope.get("payload")
    try:
        _validate_payload(payload)
    except ProvenanceError as exc:
        return ProvenanceVerificationResult(
            ok=False,
            classification="INVALID_V2",
            envelope_schema=ENVELOPE_SCHEMA_V2,
            envelope_jcs_sha256="",
            error=f"INVALID_PAYLOAD:{exc}",
        )

    core = {
        "envelope_schema": envelope["envelope_schema"],
        "canonicalization": envelope["canonicalization"],
        "signing_domain": envelope["signing_domain"],
        "signature_policy": dict(policy),
        "payload": dict(payload),  # type: ignore[arg-type]
    }
    jcs_bytes = jcs_canonical_bytes(core, require_rfc8785=True)
    jcs_sha256 = hashlib.sha256(jcs_bytes).hexdigest()
    preimage = SIGNING_DOMAIN_V2.encode("ascii") + b"\x00" + jcs_bytes

    sigs = envelope.get("signatures")
    if not isinstance(sigs, list):
        return ProvenanceVerificationResult(
            ok=False,
            classification="INVALID_V2",
            envelope_schema=ENVELOPE_SCHEMA_V2,
            envelope_jcs_sha256=jcs_sha256,
            error="SIGNATURES_NOT_LIST",
        )

    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    seen_algs: Dict[str, str] = {}

    for sig_entry in sigs:
        if not isinstance(sig_entry, Mapping):
            return ProvenanceVerificationResult(
                ok=False,
                classification="INVALID_V2",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error="MALFORMED_SIGNATURE_ENTRY",
            )
        alg = sig_entry.get("alg")
        key_id = sig_entry.get("key_id")
        fp = sig_entry.get("pubkey_fingerprint_sha256")
        sig_b64 = sig_entry.get("sig_b64")
        if alg not in REQUIRED_ALGORITHMS:
            return ProvenanceVerificationResult(
                ok=False,
                classification="INVALID_V2",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"DISALLOWED_ALGORITHM:{alg}",
            )
        if alg in seen_algs:
            return ProvenanceVerificationResult(
                ok=False,
                classification="INVALID_V2",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"DUPLICATE_ALGORITHM:{alg}",
            )
        if not isinstance(key_id, str) or not isinstance(fp, str) or not isinstance(sig_b64, str):
            return ProvenanceVerificationResult(
                ok=False,
                classification="INVALID_V2",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error="SIGNATURE_FIELDS_MISSING",
            )
        trusted = registry.get(key_id)
        if trusted is None:
            return ProvenanceVerificationResult(
                ok=False,
                classification="UNTRUSTED_KEY",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"UNKNOWN_KEY_ID:{key_id}",
            )
        if trusted.revoked:
            return ProvenanceVerificationResult(
                ok=False,
                classification="REVOKED_KEY",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"KEY_REVOKED:{key_id}",
            )
        if trusted.alg != alg:
            return ProvenanceVerificationResult(
                ok=False,
                classification="INVALID_V2",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"KEY_ALGORITHM_MISMATCH:{key_id}",
            )
        if trusted.pubkey_fingerprint_sha256.lower() != fp.lower():
            return ProvenanceVerificationResult(
                ok=False,
                classification="INVALID_V2",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"KEY_FINGERPRINT_MISMATCH:{key_id}",
            )
        if trusted.valid_from and now < _parse_utc(trusted.valid_from):
            return ProvenanceVerificationResult(
                ok=False,
                classification="EXPIRED_OR_NOT_YET_VALID",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"KEY_NOT_YET_VALID:{key_id}",
            )
        if trusted.valid_until and now > _parse_utc(trusted.valid_until):
            return ProvenanceVerificationResult(
                ok=False,
                classification="EXPIRED_OR_NOT_YET_VALID",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"KEY_EXPIRED:{key_id}",
            )

        try:
            sig_bytes = base64.b64decode(sig_b64, validate=True)
            pub_raw = trusted.public_bytes()
            if alg == "Ed25519":
                Ed25519PublicKey.from_public_bytes(pub_raw).verify(sig_bytes, preimage)
            else:
                MLDSA65PublicKey.from_public_bytes(pub_raw).verify(sig_bytes, preimage)
        except (ValueError, InvalidSignature):
            return ProvenanceVerificationResult(
                ok=False,
                classification="SIGNATURE_INVALID",
                envelope_schema=ENVELOPE_SCHEMA_V2,
                envelope_jcs_sha256=jcs_sha256,
                error=f"INVALID_SIGNATURE:{alg}",
            )
        seen_algs[alg] = key_id

    missing = [a for a in REQUIRED_ALGORITHMS if a not in seen_algs]
    if missing:
        return ProvenanceVerificationResult(
            ok=False,
            classification="DOWNGRADE_REJECTED",
            envelope_schema=ENVELOPE_SCHEMA_V2,
            envelope_jcs_sha256=jcs_sha256,
            error=f"MISSING_REQUIRED_ALGORITHMS:{','.join(missing)}",
        )

    return ProvenanceVerificationResult(
        ok=True,
        classification="VERIFIED_HYBRID_ED25519_MLDSA65_V2",
        envelope_schema=ENVELOPE_SCHEMA_V2,
        envelope_jcs_sha256=jcs_sha256,
        verified_key_ids=tuple(seen_algs[a] for a in REQUIRED_ALGORITHMS),
    )
