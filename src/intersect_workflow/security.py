"""Zero-Trust Security, RBAC Authorization, Tamper-Evident Ledger & Capsule Hardening (Sprints 4 & 10).

Implements:
- Role, Permission, Principal & RBACAuthorizer: Role-Based Access Control for
  principal investigators, safety officers, operators, federated services, and auditors.
- MessageSigner: HMAC-SHA256 signing and verification for IntersectMessage envelopes.
- TamperEvidentAuditChain: SHA-256 hash-chained provenance & execution ledger with
  cryptographic integrity verification (`verify_integrity`).
- Sprint 10 Objective H Security Hardening:
  * `verify_receipt_signature()`: Cryptographic HMAC-SHA256 receipt verification.
  * `verify_artifact_hash()`: Constant-time SHA-256 artifact payload verification.
  * `verify_capsule_integrity()`: Multi-layer tamper detection across Tierkreis graphs,
    Nexus audit chains, artifact manifests/blobs, Mermin-M3 entropy receipts,
    hardware execution receipts, and capsule signatures.
  * `ReplayProtectionLedger`: Anti-replay enforcement over (`nonce`, `execution_id`, `capsule_id`).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

from .microservices import IntersectMessage
from .models import utc_now
from .signing_key import resolve_signing_key


class Role(str, Enum):
    """Standard INTERSECT operational roles."""

    PRINCIPAL_INVESTIGATOR = "PRINCIPAL_INVESTIGATOR"
    SAFETY_OFFICER = "SAFETY_OFFICER"
    LAB_OPERATOR = "LAB_OPERATOR"
    FEDERATED_SERVICE = "FEDERATED_SERVICE"
    AUDITOR = "AUDITOR"


class Permission(str, Enum):
    """Granular permissions for INTERSECT workflow and capability operations."""

    EXECUTE_WORKFLOW = "EXECUTE_WORKFLOW"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    APPROVE_HITL = "APPROVE_HITL"
    INJECT_DIGITAL_TWIN = "INJECT_DIGITAL_TWIN"
    REPLAY_DLQ = "REPLAY_DLQ"
    READ_AUDIT = "READ_AUDIT"
    STAGE_DATA = "STAGE_DATA"
    SUBMIT_HPC_JOB = "SUBMIT_HPC_JOB"


ROLE_PERMISSIONS: Dict[Role, Set[Permission]] = {
    Role.PRINCIPAL_INVESTIGATOR: {
        Permission.EXECUTE_WORKFLOW,
        Permission.EMERGENCY_STOP,
        Permission.APPROVE_HITL,
        Permission.INJECT_DIGITAL_TWIN,
        Permission.REPLAY_DLQ,
        Permission.READ_AUDIT,
        Permission.STAGE_DATA,
        Permission.SUBMIT_HPC_JOB,
    },
    Role.SAFETY_OFFICER: {
        Permission.EMERGENCY_STOP,
        Permission.APPROVE_HITL,
        Permission.INJECT_DIGITAL_TWIN,
        Permission.READ_AUDIT,
    },
    Role.LAB_OPERATOR: {
        Permission.EXECUTE_WORKFLOW,
        Permission.EMERGENCY_STOP,
        Permission.APPROVE_HITL,
        Permission.REPLAY_DLQ,
        Permission.READ_AUDIT,
        Permission.STAGE_DATA,
    },
    Role.FEDERATED_SERVICE: {
        Permission.EXECUTE_WORKFLOW,
        Permission.STAGE_DATA,
        Permission.SUBMIT_HPC_JOB,
        Permission.READ_AUDIT,
    },
    Role.AUDITOR: {
        Permission.READ_AUDIT,
    },
}


class AuthorizationError(PermissionError):
    """Raised when a principal lacks the required permission for an operation."""


@dataclass(frozen=True)
class Principal:
    """Authenticated user or service identity."""

    principal_id: str
    name: str
    roles: Set[Role]
    facility_id: str = "ornl.acl"
    api_token: Optional[str] = None

    def has_permission(self, permission: Permission) -> bool:
        for role in self.roles:
            if permission in ROLE_PERMISSIONS.get(role, set()):
                return True
        return False


class RBACAuthorizer:
    """Manages principals, API tokens, and permission enforcement."""

    def __init__(self, enforce_strict: bool = False) -> None:
        self.enforce_strict = enforce_strict
        self.principals_by_id: Dict[str, Principal] = {}
        self.principals_by_token: Dict[str, Principal] = {}
        self.access_log: List[Dict[str, Any]] = []

    def register_principal(self, principal: Principal) -> None:
        self.principals_by_id[principal.principal_id] = principal
        if principal.api_token:
            self.principals_by_token[principal.api_token] = principal

    def authorize(
        self,
        principal_or_token: Optional[str],
        required_permission: Permission,
        resource: str = "workflow",
    ) -> Principal:
        """Verify that principal_or_token holds required_permission; log and raise on failure."""
        principal: Optional[Principal] = None
        if principal_or_token:
            principal = self.principals_by_token.get(
                principal_or_token
            ) or self.principals_by_id.get(principal_or_token)
            if principal is None and principal_or_token in Role.__members__:
                role = Role[principal_or_token]
                principal = Principal(
                    principal_id=f"role:{role.value.lower()}",
                    name=role.value,
                    roles={role},
                )

        if principal is None:
            if not self.enforce_strict:
                principal = Principal(
                    principal_id="system:default_pi",
                    name="Default System PI",
                    roles={Role.PRINCIPAL_INVESTIGATOR},
                )
            else:
                self.access_log.append(
                    {
                        "principal_id": str(principal_or_token),
                        "permission": required_permission.value,
                        "resource": resource,
                        "allowed": False,
                        "timestamp": utc_now().isoformat(),
                    }
                )
                raise AuthorizationError(
                    f"Unauthenticated principal '{principal_or_token}' denied '{required_permission.value}'."
                )

        allowed = principal.has_permission(required_permission)
        self.access_log.append(
            {
                "principal_id": principal.principal_id,
                "permission": required_permission.value,
                "resource": resource,
                "allowed": allowed,
                "timestamp": utc_now().isoformat(),
            }
        )
        if not allowed:
            raise AuthorizationError(
                f"Principal '{principal.principal_id}' with roles {[r.value for r in principal.roles]} "
                f"lacks permission '{required_permission.value}' on '{resource}'."
            )
        return principal


class MessageSigner:
    """HMAC-SHA256 cryptographic signer and verifier for IntersectMessage envelopes."""

    def __init__(self, secret_key: Optional[str] = None) -> None:
        self._key = resolve_signing_key(secret_key).encode("utf-8")

    def compute_signature(self, message: IntersectMessage) -> str:
        canonical = json.dumps(
            {
                "message_id": message.message_id,
                "correlation_id": message.correlation_id,
                "topic": message.topic,
                "kind": message.kind.value,
                "sender_id": message.sender_id,
                "payload": message.payload,
            },
            sort_keys=True,
            default=str,
        ).encode("utf-8")
        return hmac.new(self._key, canonical, hashlib.sha256).hexdigest()

    def sign_message(self, message: IntersectMessage) -> IntersectMessage:
        """Return a new IntersectMessage with x-intersect-hmac-sha256 header attached."""
        sig = self.compute_signature(message)
        return IntersectMessage(
            topic=message.topic,
            kind=message.kind,
            sender_id=message.sender_id,
            payload=dict(message.payload),
            message_id=message.message_id,
            correlation_id=message.correlation_id,
            reply_to=message.reply_to,
            timestamp=message.timestamp,
            headers={**message.headers, "x-intersect-hmac-sha256": sig},
        )

    def verify_message(self, message: IntersectMessage) -> bool:
        """Verify the HMAC-SHA256 signature header on an IntersectMessage."""
        provided = message.headers.get("x-intersect-hmac-sha256")
        if not provided:
            return False
        expected = self.compute_signature(message)
        return hmac.compare_digest(provided, expected)


@dataclass
class AuditLedgerBlock:
    """Single block in the SHA-256 tamper-evident audit chain."""

    index: int
    event_type: str
    actor_id: str
    payload: Dict[str, Any]
    prev_hash: str
    payload_hash: str
    block_hash: str
    timestamp: str = field(default_factory=lambda: utc_now().isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "event_type": self.event_type,
            "actor_id": self.actor_id,
            "payload": self.payload,
            "prev_hash": self.prev_hash,
            "payload_hash": self.payload_hash,
            "block_hash": self.block_hash,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AuditLedgerBlock":
        return cls(
            index=int(data["index"]),
            event_type=str(data["event_type"]),
            actor_id=str(data["actor_id"]),
            payload=dict(data["payload"]),
            prev_hash=str(data["prev_hash"]),
            payload_hash=str(data["payload_hash"]),
            block_hash=str(data["block_hash"]),
            timestamp=str(data["timestamp"]),
        )


class ReplayProtectionLedger:
    """Anti-replay registry tracking seen (`nonce`, `execution_id`, `capsule_id`) identifiers."""

    def __init__(self) -> None:
        self.seen_nonces: Set[str] = set()
        self.seen_execution_ids: Set[str] = set()
        self.seen_capsule_ids: Set[str] = set()

    def verify_and_record(
        self,
        *,
        nonce: str,
        execution_id: str,
        capsule_id: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        """Check that identifiers are fresh and non-empty; record them atomically on success."""
        if not nonce or not str(nonce).strip():
            return False, "Missing or empty replay-protection nonce"
        if not execution_id or not str(execution_id).strip():
            return False, "Missing or empty execution_id"
        if capsule_id is not None and not str(capsule_id).strip():
            return False, "Empty capsule_id is not permitted"

        if nonce in self.seen_nonces:
            return False, f"Replay detected: duplicate nonce '{nonce}'"
        if execution_id in self.seen_execution_ids:
            return False, f"Replay detected: duplicate execution_id '{execution_id}'"
        if capsule_id is not None and capsule_id in self.seen_capsule_ids:
            return False, f"Replay detected: duplicate capsule_id '{capsule_id}'"

        self.seen_nonces.add(nonce)
        self.seen_execution_ids.add(execution_id)
        if capsule_id is not None:
            self.seen_capsule_ids.add(capsule_id)
        return True, None

    def validate_execution(
        self,
        execution_or_capsule: Any,
        *,
        nonce: Optional[str] = None,
        capsule_id: Optional[str] = None,
    ) -> bool:
        """Boolean replay-protection check rejecting duplicate execution_id / nonce / capsule_id (AC-H2)."""
        try:
            if hasattr(execution_or_capsule, "execution_id") and hasattr(
                execution_or_capsule, "nonce"
            ):
                eff_exec = str(execution_or_capsule.execution_id)
                eff_nonce = str(nonce if nonce is not None else execution_or_capsule.nonce)
                eff_cap = str(
                    capsule_id
                    if capsule_id is not None
                    else getattr(execution_or_capsule, "capsule_id", "")
                ) or None
            elif isinstance(execution_or_capsule, dict):
                eff_exec = str(execution_or_capsule.get("execution_id", ""))
                eff_nonce = str(
                    nonce if nonce is not None else execution_or_capsule.get("nonce", "")
                )
                eff_cap = str(
                    capsule_id
                    if capsule_id is not None
                    else execution_or_capsule.get("capsule_id", "")
                ) or None
            else:
                eff_exec = str(execution_or_capsule or "")
                eff_nonce = str(nonce if nonce is not None else f"nonce:{eff_exec}")
                eff_cap = capsule_id
            ok, _ = self.verify_and_record(
                nonce=eff_nonce, execution_id=eff_exec, capsule_id=eff_cap
            )
            return bool(ok)
        except Exception:
            return False


def verify_receipt_signature(
    receipt: Any,
    secret_key: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """Fail-closed HMAC-SHA256 signature verification for hardware & entropy receipts."""
    key = resolve_signing_key(secret_key)
    from .quantum_hardware_contracts import QuantumExecutionReceipt, canonical_json_dumps

    if isinstance(receipt, QuantumExecutionReceipt):
        provided_sig = receipt.signature_hmac_sha256
        signable = receipt.signable_body()
    elif isinstance(receipt, dict):
        # Support Quantum Origin envelope {"receipt": {...}} or direct receipt dict
        inner = receipt["receipt"] if ("receipt" in receipt and isinstance(receipt["receipt"], dict)) else receipt
        provided_sig = inner.get("signature_hmac_sha256")
        if "backend_id" in inner and "calibration_sha256" in inner:
            try:
                parsed = QuantumExecutionReceipt.from_dict(inner)
            except Exception as exc:
                return False, f"Malformed QuantumExecutionReceipt: {exc}"
            signable = parsed.signable_body()
        else:
            signable = {
                k: v
                for k, v in inner.items()
                if k not in ("receipt_sha256", "signature_hmac_sha256")
            }
    else:
        return False, f"Unsupported receipt object type '{type(receipt).__name__}'"

    if not provided_sig or not isinstance(provided_sig, str):
        return False, "Receipt missing 'signature_hmac_sha256'"

    expected_sig = hmac.new(
        key.encode("utf-8"),
        canonical_json_dumps(signable).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(provided_sig, expected_sig):
        return False, "Receipt signature mismatch (HMAC-SHA256 verification failed)"
    return True, None


def verify_signature(
    receipt: Any,
    secret_key: Optional[str] = None,
) -> bool:
    """Boolean fail-closed receipt signature verifier (AC-H1, AC-H4)."""
    try:
        ok, _ = verify_receipt_signature(receipt, secret_key=secret_key)
        return bool(ok)
    except Exception:
        return False


def verify_security_object(
    target: Any,
    *,
    secret_key: Optional[str] = None,
    replay_ledger: Optional[ReplayProtectionLedger] = None,
) -> bool:
    """Universal fail-closed boolean security verifier that never returns True on error (AC-H4)."""
    try:
        if target is None:
            return False
        from .workflow_capsule import WorkflowCapsule

        if isinstance(target, WorkflowCapsule) or (
            isinstance(target, dict) and "capsule_id" in target and "tierkreis_graph_sha256" in target
        ):
            ok, _ = verify_capsule_integrity(
                target, secret_key=secret_key, replay_ledger=replay_ledger
            )
            return bool(ok)
        ok_sig, _ = verify_receipt_signature(target, secret_key=secret_key)
        return bool(ok_sig)
    except Exception:
        return False


def verify_artifact_hash(
    artifact: Any,
    content: Union[bytes, str, Dict[str, Any], List[Any]],
) -> Tuple[bool, Optional[str]]:
    """Verify artifact content bytes against an ArtifactDescriptor or descriptor dict."""
    from .artifact_registry import ArtifactDescriptor, compute_artifact_sha256

    if isinstance(artifact, ArtifactDescriptor):
        expected_sha = artifact.sha256
        art_id = artifact.artifact_id
        versions = artifact.versions
    elif isinstance(artifact, dict):
        expected_sha = str(artifact.get("sha256", ""))
        art_id = str(artifact.get("artifact_id", "<unknown>"))
        versions = artifact.get("versions") or []
    else:
        return False, f"Unsupported artifact descriptor type '{type(artifact).__name__}'"

    if len(expected_sha) != 64:
        return False, f"Artifact '{art_id}' has invalid 64-hex sha256 '{expected_sha}'"

    actual_sha = compute_artifact_sha256(content)
    if not hmac.compare_digest(expected_sha, actual_sha):
        return (
            False,
            f"Artifact '{art_id}' hash mismatch (expected {expected_sha}, got {actual_sha})",
        )

    if versions:
        last_v = versions[-1]
        last_v_sha = last_v.sha256 if hasattr(last_v, "sha256") else str(last_v.get("sha256", ""))
        if not hmac.compare_digest(expected_sha, last_v_sha):
            return (
                False,
                f"Artifact '{art_id}' descriptor sha256 disagrees with latest version sha256",
            )

    return True, None


def verify_capsule_integrity(
    capsule: Any,
    *,
    secret_key: Optional[str] = None,
    replay_ledger: Optional[ReplayProtectionLedger] = None,
) -> Tuple[bool, Optional[str]]:
    """Multi-layer fail-closed integrity and tamper detector for WorkflowCapsule.

    ``secret_key=None`` resolves the key from the environment and fails closed if none
    is set. It previously meant "skip signature verification entirely" while still
    returning ``(True, None)``, which contradicted this module's fail-closed contract.
    """
    key = resolve_signing_key(secret_key)
    from .artifact_registry import ArtifactManifest
    from .quantum_hardware_contracts import canonical_json_dumps
    from .quantum_origin_ingestion import QuantumOriginEvidenceIngestor
    from .tierkreis_nexus_bridge import TierkreisGraph
    from .workflow_capsule import WorkflowCapsule

    if isinstance(capsule, dict):
        try:
            cap = WorkflowCapsule.from_dict(capsule)
        except Exception as exc:
            return False, f"Invalid WorkflowCapsule structure: {exc}"
    elif isinstance(capsule, WorkflowCapsule):
        cap = capsule
    else:
        return False, f"Unsupported capsule type '{type(capsule).__name__}'"

    # 1. Nonce / execution_id / capsule_id presence & optional anti-replay check
    if not cap.capsule_id.strip() or not cap.execution_id.strip() or not cap.nonce.strip():
        return False, "Capsule missing required capsule_id, execution_id, or nonce"
    if replay_ledger is not None:
        fresh, replay_err = replay_ledger.verify_and_record(
            nonce=cap.nonce,
            execution_id=cap.execution_id,
            capsule_id=cap.capsule_id,
        )
        if not fresh:
            return False, replay_err

    # 2. TierkreisGraph canonical SHA-256 verification
    try:
        graph = TierkreisGraph.from_dict(cap.tierkreis_graph)
    except Exception as exc:
        return False, f"Corrupted TierkreisGraph inside capsule: {exc}"
    actual_graph_sha = graph.sha256()
    if not hmac.compare_digest(actual_graph_sha, cap.tierkreis_graph_sha256):
        return (
            False,
            f"TierkreisGraph SHA-256 tampered (expected {cap.tierkreis_graph_sha256}, got {actual_graph_sha})",
        )

    # 3. Nexus TamperEvidentAuditChain verification
    if not cap.nexus_audit_chain:
        return False, "Capsule missing Nexus audit chain blocks"
    try:
        chain = TamperEvidentAuditChain.from_dicts(cap.nexus_audit_chain)
    except Exception as exc:
        return False, f"Malformed Nexus audit chain: {exc}"
    chain_ok, chain_err = chain.verify_integrity()
    if not chain_ok:
        return False, f"Nexus audit chain tampered: {chain_err}"
    first_graph_sha = chain.blocks[0].payload.get("graph_sha256")
    if first_graph_sha and not hmac.compare_digest(str(first_graph_sha), actual_graph_sha):
        return False, "Audit chain genesis graph_sha256 disagrees with TierkreisGraph"

    # 4. ArtifactManifest & embedded blob SHA-256 verification
    try:
        manifest = ArtifactManifest.from_dict(cap.artifact_manifest)
    except Exception as exc:
        return False, f"Malformed ArtifactManifest in capsule: {exc}"
    recomputed_manifest_sha = manifest.compute_manifest_sha256()
    if not hmac.compare_digest(recomputed_manifest_sha, manifest.manifest_sha256):
        return (
            False,
            f"ArtifactManifest SHA-256 tampered (expected {manifest.manifest_sha256}, got {recomputed_manifest_sha})",
        )
    for aid, desc in manifest.artifacts.items():
        if aid not in cap.artifact_blobs:
            return False, f"Capsule missing embedded blob for manifest artifact '{aid}'"
        try:
            raw_blob = base64.b64decode(cap.artifact_blobs[aid], validate=True)
        except Exception as exc:
            return False, f"Invalid base64 artifact blob for '{aid}': {exc}"
        art_ok, art_err = verify_artifact_hash(desc, raw_blob)
        if not art_ok:
            return False, art_err

    # 5. Hardware execution receipts verification
    for idx, hw_rec in enumerate(cap.hardware_receipts):
        sig_ok, sig_err = verify_receipt_signature(hw_rec, secret_key=key)
        if not sig_ok:
            return False, f"Hardware receipt #{idx} failed verification: {sig_err}"

    # 6. Quantum Origin Mermin-M3 entropy receipts verification
    ingestor = QuantumOriginEvidenceIngestor()
    for idx, qo_bundle in enumerate(cap.entropy_receipts):
        try:
            ingestor.ingest(qo_bundle, signing_key=key)
        except Exception as exc:
            return False, f"Quantum Origin entropy bundle #{idx} failed verification: {exc}"

    # 7. Top-level capsule_sha256 & HMAC signature verification
    recomputed_cap_sha = cap.compute_capsule_sha256()
    if not hmac.compare_digest(recomputed_cap_sha, cap.capsule_sha256):
        return (
            False,
            f"Capsule top-level SHA-256 tampered (expected {cap.capsule_sha256}, got {recomputed_cap_sha})",
        )

    if not cap.signature_hmac_sha256:
        return False, "Capsule missing required signature_hmac_sha256"
    expected_cap_sig = hmac.new(
        key.encode("utf-8"),
        canonical_json_dumps(
            {
                "capsule_body": cap.signable_body(),
                "capsule_sha256": recomputed_cap_sha,
            }
        ).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(cap.signature_hmac_sha256, expected_cap_sig):
        return False, "Capsule HMAC-SHA256 signature verification failed"

    return True, None


class TamperEvidentAuditChain:
    """Cryptographic SHA-256 hash-chained audit ledger for scientific provenance integrity."""

    GENESIS_HASH = "0" * 64

    def __init__(self) -> None:
        self.blocks: List[AuditLedgerBlock] = []

    @staticmethod
    def _hash_payload(payload: Dict[str, Any]) -> str:
        canonical = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    @staticmethod
    def _compute_block_hash(
        index: int,
        event_type: str,
        actor_id: str,
        prev_hash: str,
        payload_hash: str,
        timestamp: str,
    ) -> str:
        material = f"{index}|{event_type}|{actor_id}|{prev_hash}|{payload_hash}|{timestamp}"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def append_record(
        self,
        event_type: str,
        actor_id: str,
        payload: Dict[str, Any],
    ) -> AuditLedgerBlock:
        """Append a new cryptographically linked block to the audit chain."""
        index = len(self.blocks)
        prev_hash = self.blocks[-1].block_hash if self.blocks else self.GENESIS_HASH
        ts = utc_now().isoformat()
        payload_hash = self._hash_payload(payload)
        block_hash = self._compute_block_hash(
            index=index,
            event_type=event_type,
            actor_id=actor_id,
            prev_hash=prev_hash,
            payload_hash=payload_hash,
            timestamp=ts,
        )
        block = AuditLedgerBlock(
            index=index,
            event_type=event_type,
            actor_id=actor_id,
            payload=dict(payload),
            prev_hash=prev_hash,
            payload_hash=payload_hash,
            block_hash=block_hash,
            timestamp=ts,
        )
        self.blocks.append(block)
        return block

    def to_dicts(self) -> List[Dict[str, Any]]:
        return [b.to_dict() for b in self.blocks]

    @classmethod
    def from_dicts(cls, blocks_data: Sequence[Dict[str, Any]]) -> "TamperEvidentAuditChain":
        chain = cls()
        chain.blocks = [AuditLedgerBlock.from_dict(b) for b in blocks_data]
        return chain

    def verify_integrity(self) -> Tuple[bool, Optional[str]]:
        """Verify all payload hashes, block hashes, and prev_hash links across the chain."""
        for idx, block in enumerate(self.blocks):
            if block.index != idx:
                return (
                    False,
                    f"Block sequence index mismatch at position {idx} (got {block.index}).",
                )
            expected_prev = (
                self.blocks[idx - 1].block_hash if idx > 0 else self.GENESIS_HASH
            )
            if block.prev_hash != expected_prev:
                return (
                    False,
                    f"Block {idx} prev_hash mismatch (expected {expected_prev}, got {block.prev_hash}).",
                )
            recomputed_payload_hash = self._hash_payload(block.payload)
            if block.payload_hash != recomputed_payload_hash:
                return (
                    False,
                    f"Block {idx} payload_hash tampered (expected {recomputed_payload_hash}, got {block.payload_hash}).",
                )
            recomputed_block_hash = self._compute_block_hash(
                index=block.index,
                event_type=block.event_type,
                actor_id=block.actor_id,
                prev_hash=block.prev_hash,
                payload_hash=block.payload_hash,
                timestamp=block.timestamp,
            )
            if block.block_hash != recomputed_block_hash:
                return (
                    False,
                    f"Block {idx} block_hash mismatch (expected {recomputed_block_hash}, got {block.block_hash}).",
                )
        return (True, None)

    @staticmethod
    def verify_receipt_signature(
        receipt: Any,
        secret_key: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        return verify_receipt_signature(receipt, secret_key=secret_key)

    @staticmethod
    def verify_artifact_hash(
        artifact: Any,
        content: Union[bytes, str, Dict[str, Any], List[Any]],
    ) -> Tuple[bool, Optional[str]]:
        return verify_artifact_hash(artifact, content)

    @staticmethod
    def verify_capsule_integrity(
        capsule: Any,
        *,
        secret_key: Optional[str] = None,
        replay_ledger: Optional[ReplayProtectionLedger] = None,
    ) -> Tuple[bool, Optional[str]]:
        return verify_capsule_integrity(
            capsule, secret_key=secret_key, replay_ledger=replay_ledger
        )
