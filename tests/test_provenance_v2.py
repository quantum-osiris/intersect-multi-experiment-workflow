"""Offline verification suite for RFC 8785 JCS and INTERSECT provenance envelope v2."""

from __future__ import annotations

import copy
import json
import pathlib
from datetime import datetime, timezone

import pytest

from intersect_workflow.provenance_v2 import (
    CAPSULE_SCHEMA_V2,
    CRYPTO_V2_AVAILABLE,
    ENVELOPE_SCHEMA_V2,
    TrustedKeyRegistry,
    export_public_key_entry,
    sign_provenance_envelope_v2,
    verify_provenance_envelope_v2,
)
from intersect_workflow.quantum_hardware_contracts import canonical_json_dumps


def test_canonical_json_dumps_rfc8785_golden_vectors() -> None:
    # Integral float normalization, -0.0 -> 0, compact separators, UTF-16 key ordering
    obj = {"b": 1.0, "a": -0.0, "\u20ac": "euro", "\U0001f600": "smile", "\uffff": "max"}
    out = canonical_json_dumps(obj)
    assert out == '{"a":0,"b":1,"€":"euro","😀":"smile","\uffff":"max"}'

    with pytest.raises(ValueError):
        canonical_json_dumps({"bad": float("nan")})
    with pytest.raises(ValueError):
        canonical_json_dumps({"bad": float("inf")})


@pytest.mark.skipif(not CRYPTO_V2_AVAILABLE, reason="cryptography>=47 with ML-DSA-65 required")
def test_dual_signature_v2_roundtrip_and_fail_closed_guards() -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

    # Ephemeral test-only keys (zero production keys generated or stored)
    ed_priv = Ed25519PrivateKey.generate()
    ml_priv = MLDSA65PrivateKey.generate()
    ed_entry = export_public_key_entry(
        ed_priv.public_key(),
        key_id="test-ed25519-01",
        alg="Ed25519",
        valid_from="2026-01-01T00:00:00Z",
        valid_until="2027-01-01T00:00:00Z",
    )
    ml_entry = export_public_key_entry(
        ml_priv.public_key(),
        key_id="test-mldsa65-01",
        alg="ML-DSA-65",
        valid_from="2026-01-01T00:00:00Z",
        valid_until="2027-01-01T00:00:00Z",
    )
    registry = TrustedKeyRegistry([ed_entry, ml_entry])

    payload = {
        "capsule_schema": CAPSULE_SCHEMA_V2,
        "capsule_id": "cap-test-001",
        "execution_id": "exec-test-001",
        "execution_class": "CLASSICAL_SIMULATOR",
        "source_revision": {
            "repo": "quantum-osiris/intersect-multi-experiment-workflow",
            "commit_sha": "a" * 40,
            "tree_sha": "b" * 40,
            "dirty": False,
        },
        "manifest_ref": {
            "manifest_path": "SHA256SUMS.txt",
            "manifest_sha256": "c" * 64,
        },
        "artifact_hashes": {
            "capsule_body_sha256": "d" * 64,
            "tierkreis_graph_sha256": "e" * 64,
        },
        "issued_at_utc": "2026-12-10T19:00:00Z",
    }
    env = sign_provenance_envelope_v2(
        payload,
        ed25519_private_key=ed_priv,
        ed25519_key_id="test-ed25519-01",
        mldsa65_private_key=ml_priv,
        mldsa65_key_id="test-mldsa65-01",
    )
    assert env["envelope_schema"] == ENVELOPE_SCHEMA_V2

    now = datetime(2026, 12, 10, 19, 30, tzinfo=timezone.utc)
    res = verify_provenance_envelope_v2(env, registry, now_utc=now)
    assert res.ok is True
    assert res.classification == "VERIFIED_HYBRID_ED25519_MLDSA65_V2"
    assert res.verified_key_ids == ("test-ed25519-01", "test-mldsa65-01")

    # 1. Tampered payload fails closed
    tampered = copy.deepcopy(env)
    tampered["payload"]["execution_class"] = "PHYSICAL_QPU"
    assert verify_provenance_envelope_v2(tampered, registry, now_utc=now).ok is False

    # 2. Missing ML-DSA-65 (classical-only downgrade) fails closed
    only_ed = copy.deepcopy(env)
    only_ed["signatures"] = [s for s in only_ed["signatures"] if s["alg"] == "Ed25519"]
    r_ed = verify_provenance_envelope_v2(only_ed, registry, now_utc=now)
    assert r_ed.ok is False and "MISSING_REQUIRED_ALGORITHMS" in (r_ed.error or "")

    # 3. Duplicate algorithm fails closed
    dup = copy.deepcopy(env)
    dup["signatures"] = [dup["signatures"][0], copy.deepcopy(dup["signatures"][0])]
    r_dup = verify_provenance_envelope_v2(dup, registry, now_utc=now)
    assert r_dup.ok is False and "DUPLICATE_ALGORITHM" in (r_dup.error or "")

    # 4. Unknown top-level field / HMAC smuggling fails closed
    smuggled = copy.deepcopy(env)
    smuggled["signature_hmac_sha256"] = "0" * 64
    assert verify_provenance_envelope_v2(smuggled, registry, now_utc=now).ok is False

    # 5. Revoked key fails closed
    revoked_reg = TrustedKeyRegistry(
        [
            ed_entry,
            export_public_key_entry(
                ml_priv.public_key(),
                key_id="test-mldsa65-01",
                alg="ML-DSA-65",
                revoked=True,
            ),
        ]
    )
    r_rev = verify_provenance_envelope_v2(env, revoked_reg, now_utc=now)
    assert r_rev.ok is False and r_rev.classification == "REVOKED_KEY"

    # 6. Expired key fails closed
    r_exp = verify_provenance_envelope_v2(
        env, registry, now_utc=datetime(2028, 1, 1, tzinfo=timezone.utc)
    )
    assert r_exp.ok is False and r_exp.classification == "EXPIRED_OR_NOT_YET_VALID"


def test_legacy_v1_capsule_immutable_and_opt_in_only() -> None:
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    capsule_v1 = json.loads((repo_root / "reproducibility" / "capsule.json").read_text(encoding="utf-8"))
    empty_registry = TrustedKeyRegistry()

    # Default mode rejects v1 downgrade fail-closed
    denied = verify_provenance_envelope_v2(capsule_v1, empty_registry)
    assert denied.ok is False
    assert denied.classification == "DOWNGRADE_REJECTED"
    assert denied.error == "LEGACY_V1_DISALLOWED_BY_DEFAULT"

    # Explicit opt-in classifies as LEGACY_HMAC_V1_INTEGRITY_ONLY with warning
    allowed = verify_provenance_envelope_v2(capsule_v1, empty_registry, allow_legacy_hmac_v1=True)
    assert allowed.ok is True
    assert allowed.classification == "LEGACY_HMAC_V1_INTEGRITY_ONLY"
    assert allowed.warning and "asymmetric" in allowed.warning
