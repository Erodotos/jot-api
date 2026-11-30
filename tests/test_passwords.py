"""argon2id password hashing (T009, FR-003)."""

from jot_api.auth.passwords import hash_password, verify_password


def test_hash_is_argon2id_and_not_the_password() -> None:
    hashed = hash_password("correct horse battery")

    assert hashed.startswith("$argon2id$")
    assert "correct horse battery" not in hashed


def test_hash_is_salted() -> None:
    assert hash_password("same password") != hash_password("same password")


def test_verify_accepts_the_right_password_only() -> None:
    hashed = hash_password("correct horse battery")

    assert verify_password(hashed, "correct horse battery")
    assert not verify_password(hashed, "wrong horse battery")


def test_verify_rejects_a_malformed_hash() -> None:
    assert not verify_password("not-a-hash", "correct horse battery")
