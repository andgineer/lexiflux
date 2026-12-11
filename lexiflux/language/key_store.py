import base64
import re
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from django.apps import apps
from django.utils.crypto import salted_hmac

_SCOPE = re.compile(r"u-(\d+)")


def scope_of(user_id: int) -> str:
    return f"u-{user_id}"


def user_of(scope: str) -> int | None:
    match = _SCOPE.fullmatch(scope)
    return int(match.group(1)) if match else None


AI_KEYS_SALT = "lexiflux.ai-keys"


def _fernet(salt: str = AI_KEYS_SALT) -> Fernet:
    digest = salted_hmac(salt, "fernet", algorithm="sha256").digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(value: str, salt: str = AI_KEYS_SALT) -> str:
    return _fernet(salt).encrypt(value.encode()).decode()


def _decrypt(token: str, salt: str = AI_KEYS_SALT) -> str | None:
    try:
        return _fernet(salt).decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def decrypt(token: str, salt: str = AI_KEYS_SALT) -> str | None:
    return _decrypt(token, salt)


def _keys() -> Any:
    return apps.get_model("lexiflux", "AIKey").objects


def own_key(user_id: int, ref: str) -> str | None:
    token = _keys().filter(user_id=user_id, ref=ref).values_list("encrypted", flat=True).first()
    return _decrypt(token) if token is not None else None


def own_keys(user_id: int) -> dict[str, str]:
    keys = {}
    for ref, token in _keys().filter(user_id=user_id).values_list("ref", "encrypted"):
        value = _decrypt(token)
        if value is not None:
            keys[ref] = value
    return keys


def scoped_refs() -> frozenset[str]:
    return frozenset(
        f"{scope_of(user_id)}/{ref}" for user_id, ref in _keys().values_list("user_id", "ref")
    )


def save_own_key(user: Any, ref: str, value: str) -> None:
    encrypted = encrypt(value)
    _keys().update_or_create(user=user, ref=ref, defaults={"encrypted": encrypted})


def clear_own_key(user: Any, ref: str) -> None:
    _keys().filter(user=user, ref=ref).delete()
