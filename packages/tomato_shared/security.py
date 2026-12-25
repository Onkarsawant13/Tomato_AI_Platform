import hashlib
import hmac
import secrets


def create_api_key(pepper: str) -> tuple[str, str, str]:
    raw_key = f"tm_live_{secrets.token_urlsafe(32)}"
    key_hash = hmac.new(pepper.encode(), raw_key.encode(), hashlib.sha256).hexdigest()
    return raw_key, key_hash, raw_key[:16]


def hash_api_key(raw_key: str, pepper: str) -> str:
    return hmac.new(pepper.encode(), raw_key.encode(), hashlib.sha256).hexdigest()


def secure_hash_matches(candidate: str, stored_hash: str) -> bool:
    return hmac.compare_digest(candidate, stored_hash)
