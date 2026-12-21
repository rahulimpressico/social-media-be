from cryptography.fernet import Fernet

from app.core.config import get_settings


def encrypt(s: str) -> str:
    return Fernet(get_settings().encryption_key.encode()).encrypt(s.encode()).decode()


def decrypt(s: str) -> str:
    return Fernet(get_settings().encryption_key.encode()).decrypt(s.encode()).decode()
