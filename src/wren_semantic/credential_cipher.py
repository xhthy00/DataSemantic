"""Encrypted-at-rest execution source passwords in the private Studio volume."""

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .errors import ServiceError


class CredentialCipher:
    """Use an auto-generated key stored next to, but outside, the SQLite database.

    Back up the whole Studio volume (studio.db and the key file) together. A copy
    of only the database does not expose database passwords or allow their use.
    """

    def __init__(self, directory: Path):
        self.path = directory / "execution-sources.key"
        try:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        except OSError:
            raise self._unavailable() from None
        else:
            try:
                key = Fernet.generate_key()
                try:
                    os.write(descriptor, key)
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
            except OSError:
                raise self._unavailable() from None
        try:
            self._fernet = Fernet(self.path.read_bytes().strip())
        except (OSError, ValueError):
            raise self._unavailable() from None

    @staticmethod
    def _unavailable():
        return ServiceError(
            "SOURCE_CREDENTIAL_KEY_UNAVAILABLE",
            "执行源凭据密钥不可用，请检查并恢复 Studio 数据目录。",
            503,
        )

    def encrypt(self, value: str) -> str:
        try:
            return self._fernet.encrypt(value.encode("utf-8")).decode("ascii")
        except (ValueError, UnicodeError):
            raise ServiceError("INVALID_SOURCE", "执行源凭据无法保存。", 422) from None

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, UnicodeError):
            raise ServiceError(
                "SOURCE_CREDENTIALS_UNREADABLE",
                "执行源密码无法解密，请恢复与此数据库配套的 Studio 凭据密钥。",
                503,
            ) from None
