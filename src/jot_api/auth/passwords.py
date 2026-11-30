"""Password hashing with argon2id (FR-003, research.md R2: argon2-cffi).

Parameters are argon2-cffi's defaults, the RFC 9106 "low memory" profile (t=3, m=64 MiB, p=4).
They are stored in each hash, so they can be raised later without invalidating old hashes.
Hashing is CPU-bound and slow by design: call these from a worker thread, not the event loop.
"""

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher(type=Type.ID)


def hash_password(password: str) -> str:
    """A salted argon2id hash of `password`, in PHC string format."""
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Whether `password` matches `password_hash`. False for a wrong password or a bad hash."""
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False
