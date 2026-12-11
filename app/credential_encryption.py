from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


def encrypt_credential(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_credential(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as exc:
        raise RuntimeError(
            "The saved provider credential cannot be decrypted. "
            "Verify PROVIDER_KEY_ENCRYPTION_KEY."
        ) from exc


def validate_credential_encryption_configuration() -> None:
    _fernet()


def _fernet() -> Fernet:
    key = settings.provider_key_encryption_key
    if not key:
        raise RuntimeError(
            "PROVIDER_KEY_ENCRYPTION_KEY is required to store provider credentials."
        )
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError(
            "PROVIDER_KEY_ENCRYPTION_KEY is invalid."
        ) from exc
