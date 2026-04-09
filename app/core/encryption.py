import os
import base64
import secrets
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from dotenv import load_dotenv

load_dotenv()


def _get_key() -> bytes:
    """Load and decode the 32-byte encryption key from environment."""
    raw = os.getenv("ENCRYPTION_KEY")
    if not raw:
        raise RuntimeError(
            "ENCRYPTION_KEY not set. "
            "Generate with: python -c \"import secrets,base64; "
            "print(base64.b64encode(secrets.token_bytes(32)).decode())\""
        )
    try:
        key = base64.b64decode(raw)
    except Exception:
        raise RuntimeError("ENCRYPTION_KEY must be base64-encoded 32 bytes")
    if len(key) != 32:
        raise RuntimeError(f"ENCRYPTION_KEY must decode to 32 bytes, got {len(key)}")
    return key


def encrypt_key(plaintext: str) -> str:
    """
    Encrypt a plaintext API key.
    Returns base64(nonce + tag + ciphertext) — safe to store in DB.
    """
    key   = _get_key()
    nonce = secrets.token_bytes(12)    # 96-bit nonce, unique per encryption
    aesgcm = AESGCM(key)
    # encrypt() returns ciphertext + appended 16-byte auth tag
    ct_with_tag = aesgcm.encrypt(nonce, plaintext.encode(), None)
    # Store: nonce (12) + ct_with_tag (variable)
    combined = nonce + ct_with_tag
    return base64.b64encode(combined).decode()


def decrypt_key(encrypted: str) -> str:
    """
    Decrypt an encrypted API key.
    Raises cryptography.exceptions.InvalidTag if tampered with.
    """
    key  = _get_key()
    data = base64.b64decode(encrypted)
    nonce       = data[:12]
    ct_with_tag = data[12:]
    aesgcm = AESGCM(key)
    plaintext = aesgcm.decrypt(nonce, ct_with_tag, None)
    return plaintext.decode()


def mask_key(plaintext: str) -> str:
    """
    Produce a safe display preview of an API key.
    "sk-abc123xyz..." → "sk-abc1...xyz..."
    Never use full key in logs, responses, or UI.
    """
    if len(plaintext) <= 12:
        return "***"
    return plaintext[:8] + "..." + plaintext[-4:]
