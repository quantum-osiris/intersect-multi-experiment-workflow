"""Shared test configuration.

The signing and verification APIs no longer carry an in-tree default HMAC key, so a
key must be supplied either per call or through ``INTERSECT_SIGNING_KEY``. The suite
sets one session-wide value here rather than threading a literal through every test:
what these tests exercise is the signing and verification logic, not key management.

``tests/test_signing_key.py`` covers key handling itself, and deliberately clears this
variable so it can assert the fail-closed behaviour.
"""
from __future__ import annotations

import os

from intersect_workflow.signing_key import SIGNING_KEY_ENV_VAR

TEST_SIGNING_KEY = "intersect-test-suite-signing-key"

os.environ.setdefault(SIGNING_KEY_ENV_VAR, TEST_SIGNING_KEY)
