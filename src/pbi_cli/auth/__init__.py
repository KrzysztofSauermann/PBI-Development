"""Encrypted token cache storage using Windows DPAPI (with safe fallback on non-Windows)."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from pbi_cli.io_utils import atomic_write_path

_DPAPI_MAGIC = b"PBIDPAPI1\n"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


def default_token_cache_path() -> Path:
    """Return a user-private cache path outside any Git repository."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "pbi-development" / "msal_token_cache.dpapi"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "pbi-development" / "msal_token_cache.bin"


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


def _win32_crypt_protect(
    plaintext: bytes, description: str = "pbi-development MSAL cache"
) -> bytes:
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    blob_in = _DataBlob(len(plaintext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    blob_out = _DataBlob()

    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        description,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _win32_crypt_unprotect(ciphertext: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    blob_in = _DataBlob(len(ciphertext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    blob_out = _DataBlob()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ctypes.WinError()  # type: ignore[attr-defined]
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def dpapi_available() -> bool:
    """Return True when native Windows DPAPI is available."""
    return sys.platform == "win32"


def protect_bytes(plaintext: bytes) -> bytes:
    """Encrypt bytes with Windows DPAPI (on Windows) or return bytes unchanged on POSIX."""
    if dpapi_available():
        return _DPAPI_MAGIC + _win32_crypt_protect(plaintext)
    return plaintext


def unprotect_bytes(payload: bytes) -> bytes:
    """Decrypt DPAPI-protected bytes on Windows (or load raw bytes on POSIX)."""
    if payload.startswith(_DPAPI_MAGIC):
        if not dpapi_available():
            raise RuntimeError(
                "Token cache is encrypted with Windows DPAPI and can only be decrypted on Windows."
            )
        return _win32_crypt_unprotect(payload[len(_DPAPI_MAGIC) :])
    return payload


class DpapiTokenStore:
    """Persists an MSAL SerializableTokenCache encrypted with Windows DPAPI."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = (path or default_token_cache_path()).expanduser().resolve()

    @property
    def backend_name(self) -> str:
        return "Windows DPAPI (current user)" if dpapi_available() else "Local file (0600, POSIX)"

    def exists(self) -> bool:
        return self.path.is_file()

    def load_text(self) -> str | None:
        if not self.path.is_file():
            return None
        raw = self.path.read_bytes()
        if not raw:
            return None
        return unprotect_bytes(raw).decode("utf-8")

    def save_text(self, serialized_cache: str) -> None:
        encrypted = protect_bytes(serialized_cache.encode("utf-8"))
        with atomic_write_path(self.path) as tmp:
            tmp.write_bytes(encrypted)
            if sys.platform != "win32":
                os.chmod(tmp, 0o600)

    def clear(self) -> bool:
        if self.path.is_file():
            self.path.unlink()
            return True
        return False
