"""Zero-Trust Security, RBAC Authorization & Tamper-Evident Cryptographic Ledger (Sprint 4).

Implements:
- Role, Permission, Principal & RBACAuthorizer: Role-Based Access Control for
  principal investigators, safety officers, operators, federated services, and auditors.
- MessageSigner: HMAC-SHA256 signing and verification for IntersectMessage envelopes.
- TamperEvidentAuditChain: SHA-256 hash-chained provenance & execution ledger with
  cryptographic integrity verification (verify_integrity).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Set

from .microservices import IntersectMessage
from .models import utc_now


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

    def __init__(self, secret_key: str = "intersect-sos-default-hmac-key") -> None:
        self._key = secret_key.encode("utf-8")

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

    def verify_integrity(self) -> tuple[bool, Optional[str]]:
        """Verify all payload hashes, block hashes, and prev_hash links across the chain."""
        for idx, block in enumerate(self.blocks):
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
