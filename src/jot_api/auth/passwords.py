"""Password hashing with argon2id (FR-003, research.md R2: argon2-cffi).

Parameters are argon2-cffi's defaults, the RFC 9106 "low memory" profile (t=3, m=64 MiB, p=4).
They are stored in each hash, so they can be raised later without invalidating old hashes.
Hashing is CPU-bound and slow by design: call these from a worker thread, not the event loop.
"""

import secrets

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher(type=Type.ID)


def hash_password(password: str) -> str:
    """A salted argon2id hash of `password`, in PHC string format."""
    return _hasher.hash(password)


# A hash of a random password nobody knows, with the same parameters as real hashes. Login
# verifies against it when the email is unknown, so that path costs as much as a wrong password
# and response time does not reveal which emails have accounts (FR-005). Made at import so the
# first unknown-email login is not slower than the rest.
DUMMY_HASH = hash_password(secrets.token_urlsafe(32))


def verify_password(password_hash: str, password: str) -> bool:
    """Whether `password` matches `password_hash`. False for a wrong password or a bad hash."""
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False
