"""Central resolution of the HMAC signing key used across signing and verification.

Every signing and verification entry point in this package used to default to the
literal string ``"intersect-sos-default-hmac-key"``. Because that value ships in the
source tree, anyone able to read the repository could re-sign a tampered receipt or
capsule and have it verify, so a valid signature proved nothing about provenance.

The key is now resolved here, from an explicit argument or the environment, and there
is deliberately no in-tree default: a missing key raises rather than silently falling
back. This module imports nothing from the rest of the package so that any module can
use it without creating an import cycle.
"""
from __future__ import annotations

import os
from typing import Optional

SIGNING_KEY_ENV_VAR = "INTERSECT_SIGNING_KEY"

_MISSING_KEY_MESSAGE = (
    "No HMAC signing key is configured. Set the "
    f"{SIGNING_KEY_ENV_VAR} environment variable, or pass the key explicitly. There is "
    "deliberately no built-in default: a key committed to the source tree would let "
    "anyone forge a signature that verifies."
)


class SigningKeyNotConfiguredError(RuntimeError):
    """Raised when an HMAC operation is attempted with no signing key available."""


def resolve_signing_key(explicit: Optional[str] = None) -> str:
    """Return the HMAC signing key to use, or raise if none is configured.

    Precedence is the ``explicit`` argument, then ``INTERSECT_SIGNING_KEY``. Passing
    ``None`` means "no key supplied at this call site", not "skip verification": it
    falls through to the environment and then fails closed.

    Raises:
        SigningKeyNotConfiguredError: if no key is available, or the supplied key is
            the empty string.
    """
    if explicit is not None:
        if not explicit:
            raise SigningKeyNotConfiguredError(
                "An explicit signing key was supplied but it is empty. " + _MISSING_KEY_MESSAGE
            )
        return explicit

    from_env = os.environ.get(SIGNING_KEY_ENV_VAR)
    if from_env:
        return from_env

    raise SigningKeyNotConfiguredError(_MISSING_KEY_MESSAGE)


def signing_key_is_configured() -> bool:
    """Return True when a key is available from the environment.

    For callers that want to branch on availability (a CLI printing a clear message,
    say) instead of catching the exception.
    """
    return bool(os.environ.get(SIGNING_KEY_ENV_VAR))
