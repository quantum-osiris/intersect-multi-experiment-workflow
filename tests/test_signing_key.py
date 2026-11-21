"""Tests for HMAC signing-key resolution.

These lock in the fix for the audit finding that every signing and verification entry
point defaulted to the literal ``"intersect-sos-default-hmac-key"``, which shipped in
the source tree. Because the key was public, a tampered capsule could be re-signed and
would verify, so a valid signature proved nothing.
"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from intersect_workflow.quantum_hardware_contracts import QuantumExecutionReceipt
from intersect_workflow.security import (
    MessageSigner,
    verify_capsule_integrity,
    verify_receipt_signature,
)
from intersect_workflow.signing_key import (
    SIGNING_KEY_ENV_VAR,
    SigningKeyNotConfiguredError,
    resolve_signing_key,
    signing_key_is_configured,
)

LEGACY_DEFAULT_KEY = "intersect-sos-default-hmac-key"


def _receipt() -> QuantumExecutionReceipt:
    """A minimal valid, unsigned QuantumExecutionReceipt."""
    return QuantumExecutionReceipt(
        execution_id="exec-signing-key-test",
        backend_id="test-backend",
        provider="Test Provider",
        shots=1024,
        result_sha256="a" * 64,
        execution_timestamp="2026-11-20T00:00:00+00:00",
    )


def _no_key_env():
    """Context manager with INTERSECT_SIGNING_KEY removed from the environment."""
    return mock.patch.dict(os.environ, {}, clear=True)


class TestSigningKeyResolution(unittest.TestCase):
    def test_explicit_key_wins(self) -> None:
        with mock.patch.dict(os.environ, {SIGNING_KEY_ENV_VAR: "from-env"}):
            self.assertEqual(resolve_signing_key("explicit"), "explicit")

    def test_falls_back_to_environment(self) -> None:
        with mock.patch.dict(os.environ, {SIGNING_KEY_ENV_VAR: "from-env"}):
            self.assertEqual(resolve_signing_key(None), "from-env")

    def test_raises_when_nothing_configured(self) -> None:
        with _no_key_env():
            self.assertFalse(signing_key_is_configured())
            with self.assertRaises(SigningKeyNotConfiguredError):
                resolve_signing_key(None)

    def test_rejects_empty_explicit_key(self) -> None:
        with self.assertRaises(SigningKeyNotConfiguredError):
            resolve_signing_key("")

    def test_no_in_tree_default_remains(self) -> None:
        """The legacy shipped key must not be reachable as a default."""
        with _no_key_env():
            with self.assertRaises(SigningKeyNotConfiguredError):
                resolve_signing_key(None)
        with mock.patch.dict(os.environ, {SIGNING_KEY_ENV_VAR: "something-else"}):
            self.assertNotEqual(resolve_signing_key(None), LEGACY_DEFAULT_KEY)


class TestSigningFailsClosedWithoutKey(unittest.TestCase):
    """With no key configured, nothing signs and nothing verifies as valid."""

    def test_message_signer_requires_key(self) -> None:
        with _no_key_env():
            with self.assertRaises(SigningKeyNotConfiguredError):
                MessageSigner()

    def test_receipt_sign_requires_key(self) -> None:
        receipt = _receipt()
        with _no_key_env():
            with self.assertRaises(SigningKeyNotConfiguredError):
                receipt.sign()

    def test_receipt_verification_requires_key(self) -> None:
        receipt = _receipt().sign("a-key")
        with _no_key_env():
            with self.assertRaises(SigningKeyNotConfiguredError):
                verify_receipt_signature(receipt)

    def test_capsule_verification_none_key_no_longer_skips_checks(self) -> None:
        """``secret_key=None`` used to skip signature verification and return True."""
        with _no_key_env():
            with self.assertRaises(SigningKeyNotConfiguredError):
                verify_capsule_integrity({"capsule_id": "x", "tierkreis_graph_sha256": "y"},
                                         secret_key=None)


class TestSignatureActuallyBinds(unittest.TestCase):
    """A signature made under one key must not verify under another."""

    def _receipt(self, key: str) -> QuantumExecutionReceipt:
        return _receipt().sign(key)

    def test_right_key_verifies(self) -> None:
        ok, err = verify_receipt_signature(self._receipt("key-a"), secret_key="key-a")
        self.assertTrue(ok, err)

    def test_wrong_key_rejected(self) -> None:
        ok, _ = verify_receipt_signature(self._receipt("key-a"), secret_key="key-b")
        self.assertFalse(ok)

    def test_legacy_default_key_is_not_special(self) -> None:
        """A receipt signed with the legacy literal must not verify under another key."""
        ok, _ = verify_receipt_signature(
            self._receipt(LEGACY_DEFAULT_KEY), secret_key="operator-held-key"
        )
        self.assertFalse(ok)

    def test_tampered_receipt_rejected_under_same_key(self) -> None:
        receipt = self._receipt("key-a")
        receipt.backend_id = "swapped-backend"
        ok, _ = verify_receipt_signature(receipt, secret_key="key-a")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
