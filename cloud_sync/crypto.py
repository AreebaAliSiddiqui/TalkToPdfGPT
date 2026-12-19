import base64
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken

from cloud_sync import config

logger = logging.getLogger(__name__)
_fallback_key_warning_logged = False


class SyncConfigurationError(RuntimeError):
    pass


def _build_cipher():
    configured = config.token_encryption_key()
    if configured:
        try:
            return Fernet(configured.encode("ascii")), True
        except Exception as exc:
            raise SyncConfigurationError(
                "SYNC_TOKEN_ENCRYPTION_KEY must be a valid Fernet key."
            ) from exc

    secret = config.flask_secret_key()
    if not secret:
        raise SyncConfigurationError(
            "Set SYNC_TOKEN_ENCRYPTION_KEY or FLASK_SECRET_KEY before connecting cloud storage."
        )
    derived = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
    return Fernet(derived), False


def encrypt_token(value):
    global _fallback_key_warning_logged
    if value is None:
        return None
    cipher, configured = _build_cipher()
    if not configured and not _fallback_key_warning_logged:
        _fallback_key_warning_logged = True
        logger.warning(
            "SYNC_TOKEN_ENCRYPTION_KEY is unset; cloud tokens are encrypted with a key derived from FLASK_SECRET_KEY."
        )
    return cipher.encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_token(value):
    if value is None:
        return None
    cipher, _ = _build_cipher()
    try:
        return cipher.decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise SyncConfigurationError(
            "Stored cloud credentials cannot be decrypted. Check SYNC_TOKEN_ENCRYPTION_KEY."
        ) from exc
