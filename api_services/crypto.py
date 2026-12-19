import base64
import binascii
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class InvalidEncryptedCookies(ValueError):
    pass


class ApiCookieCipher:
    def __init__(self, key_path: Path | None = None) -> None:
        self.key_path = key_path or Path(
            os.environ.get("VIDDL_API_PRIVATE_KEY", "secrets/api_private_key.pem")
        )
        self._private_key = self._load_or_create_key()

    def _load_or_create_key(self) -> rsa.RSAPrivateKey:
        if self.key_path.exists():
            key = serialization.load_pem_private_key(
                self.key_path.read_bytes(), password=None
            )
            if not isinstance(key, rsa.RSAPrivateKey):
                raise TypeError(f"{self.key_path} does not contain an RSA private key")
            return key

        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        private_bytes = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        try:
            descriptor = os.open(
                self.key_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            return self._load_or_create_key()
        with os.fdopen(descriptor, "wb") as key_file:
            key_file.write(private_bytes)
        return key

    def public_key_armor(self) -> str:
        return self._private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")

    def decrypt(self, encrypted_cookies: str) -> str:
        try:
            envelope = json.loads(base64.b64decode(encrypted_cookies, validate=True))
            if envelope.get("version") != 1:
                raise InvalidEncryptedCookies("unsupported envelope version")
            encrypted_key = base64.b64decode(
                envelope["encrypted_key"], validate=True
            )
            nonce = base64.b64decode(envelope["nonce"], validate=True)
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            key = self._private_key.decrypt(
                encrypted_key,
                padding.OAEP(
                    mgf=padding.MGF1(algorithm=hashes.SHA256()),
                    algorithm=hashes.SHA256(),
                    label=None,
                ),
            )
            if len(nonce) != 12:
                raise InvalidEncryptedCookies("invalid nonce")
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, None).decode("utf-8")
        except InvalidEncryptedCookies:
            raise
        except (
            binascii.Error,
            AttributeError,
            KeyError,
            InvalidTag,
            TypeError,
            UnicodeDecodeError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            raise InvalidEncryptedCookies("malformed or undecryptable envelope") from exc

        if not plaintext.strip():
            raise InvalidEncryptedCookies("cookie data is empty")
        return plaintext
