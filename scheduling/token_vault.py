"""Subscriber-scoped encrypted credential vault (DPAPI on Windows + Fernet key outside SQLite)."""
import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import secrets

from cryptography.fernet import Fernet, InvalidToken

from voice_config import ROOT

DEFAULT_KEY_FILE = ROOT / "data" / ".scheduling_vault.key"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_available() -> bool:
    return os.name == "nt" and hasattr(ctypes, "windll") and hasattr(ctypes.windll, "crypt32")


def _dpapi_protect(raw: bytes) -> bytes:
    blob_in = _DATA_BLOB(len(raw), ctypes.create_string_buffer(raw, len(raw)))
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in), "PCA-Scheduling-Vault", None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise OSError("DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(cipher: bytes) -> bytes:
    blob_in = _DATA_BLOB(len(cipher), ctypes.create_string_buffer(cipher, len(cipher)))
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise OSError("DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


class TokenVault:
    """Encrypts OAuth tokens outside SQLite columns; falls back cleanly to Fernet keyfile on non-Windows."""

    def __init__(self, vault_dir: Path | None = None, key_file: Path | None = None):
        self.vault_dir = Path(vault_dir or (ROOT / "data" / "vault"))
        self.key_file = Path(key_file or DEFAULT_KEY_FILE)
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self._fernet = Fernet(self._load_or_create_key())

    def _load_or_create_key(self) -> bytes:
        env_key = os.getenv("SCHEDULING_VAULT_KEY", "").strip()
        if env_key:
            raw = env_key.encode()
            try:
                Fernet(raw)
                return raw
            except ValueError:
                return base64.urlsafe_b64encode(raw.ljust(32, b"0")[:32])
        if self.key_file.is_file():
            raw = self.key_file.read_bytes().strip()
            Fernet(raw)
            return raw
        self.key_file.parent.mkdir(parents=True, exist_ok=True)
        generated = Fernet.generate_key()
        self.key_file.write_bytes(generated)
        return generated

    def _path_for(self, vault_ref: str) -> Path:
        safe = "".join(ch for ch in vault_ref if ch.isalnum() or ch in ("-", "_"))
        if not safe or safe != vault_ref:
            raise ValueError("Invalid vault reference")
        return self.vault_dir / f"{safe}.bin"

    def save_secret(self, subscriber: str, payload: dict, *, ref: str | None = None) -> str:
        vault_ref = ref or f"google_{subscriber}_{secrets.token_hex(8)}"
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        inner = self._fernet.encrypt(raw)
        if _dpapi_available():
            try:
                sealed = b"dpapi1:" + _dpapi_protect(inner)
            except OSError:
                sealed = b"fernet1:" + inner
        else:
            sealed = b"fernet1:" + inner
        self._path_for(vault_ref).write_bytes(sealed)
        return vault_ref

    def load_secret(self, vault_ref: str) -> dict | None:
        if not vault_ref:
            return None
        path = self._path_for(vault_ref)
        if not path.is_file():
            return None
        sealed = path.read_bytes()
        if sealed.startswith(b"dpapi1:"):
            inner = _dpapi_unprotect(sealed[7:])
        elif sealed.startswith(b"fernet1:"):
            inner = sealed[8:]
        else:
            raise ValueError("Unknown vault sealing header")
        try:
            plain = self._fernet.decrypt(inner)
            data = json.loads(plain.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except (InvalidToken, ValueError):
            return None

    def delete_secret(self, vault_ref: str | None) -> None:
        if not vault_ref:
            return
        try:
            self._path_for(vault_ref).unlink(missing_ok=True)
        except ValueError:
            pass
