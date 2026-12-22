"""EPV1 authenticated storage and request-local vault keys."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import stat
import tempfile
import threading
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path

import numpy as np

MAGIC_EPV1 = b"EPV1"
NONCE_LEN = 24
TAG_LEN = 32
_PROCESS_KEY = secrets.token_bytes(32)
_LOCAL_KEY_LOCK = threading.Lock()


def default_local_vault_key_path() -> Path:
    """Location of the OS user's persistent loopback key."""
    override = os.environ.get("EPRJPHYS_LOCAL_VAULT_KEY_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    else:
        base = Path.home() / ".config"
    return base / "eprjphys" / "local_vault.key"


def _read_local_key(path: Path) -> bytes:
    """Never rotate a damaged key or follow a link to an unrelated secret."""
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Local vault key must be a regular file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Local vault key must be a private regular file")
        key = source.read(33)
        if len(key) != 32:
            raise ValueError("Expected a 256-bit local vault key")
        if os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(source.fileno(), 0o600)
    return key


@contextmanager
def _lock_key_creation(path: Path):
    # The sidecar stays in place: unlinking it while another starter is waiting
    # would let a third process lock a different inode and replace the winner.
    lock_path = path.with_name(path.name + ".lock")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            # Windows permits locking a range extending beyond EOF.
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # Also releases the OS lock if a process exits abnormally.


def load_or_create_local_vault_key(path: Path | str | None = None) -> bytes:
    """Read or atomically publish 32 raw bytes; never change the active vault scope."""
    target = default_local_vault_key_path() if path is None else Path(path).expanduser()
    with _LOCAL_KEY_LOCK:
        try:
            return _read_local_key(target)
        except FileNotFoundError:
            pass

        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with _lock_key_creation(target):
            try:
                return _read_local_key(target)
            except FileNotFoundError:
                pass

            key = secrets.token_bytes(32)
            fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".vault-", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as dest:
                    if os.name == "posix":
                        os.fchmod(dest.fileno(), 0o600)
                    dest.write(key)
                    dest.flush()
                    os.fsync(dest.fileno())
                os.replace(tmp, target)
            finally:
                with suppress(OSError):
                    os.unlink(tmp)
            return key


class VaultDecryptionError(ValueError):
    """Missing key, invalid envelope or failed authentication."""


def process_vault_key() -> bytes:
    return _PROCESS_KEY


class HostVaultBinding:
    """Embedded bridge default which can be retired by a different serving thread.

    Request scopes still use context-local tokens. A long-lived default cannot
    reset such a token from a shutdown thread or a generator finalizer.
    """

    def __init__(self, key: bytes):
        if len(key) != 32 or current_vault_key() is not _PROCESS_KEY:
            raise ValueError("Expected an unbound host and a 256-bit local vault key.")
        self.key = key
        _scope.set(self)

    def close(self) -> None:
        self.key = _PROCESS_KEY


_scope: ContextVar[bytes | HostVaultBinding] = ContextVar("vault_key", default=_PROCESS_KEY)


def current_vault_key() -> bytes:
    value = _scope.get()
    return value.key if isinstance(value, HostVaultBinding) else value


@contextmanager
def vault_key_scope(key: bytes):
    if len(key) != 32:
        raise ValueError("Expected a 256-bit vault key")
    token = _scope.set(key)
    try:
        yield
    finally:
        _scope.reset(token)


def hkdf_sha256(master_key: bytes, *, salt: bytes, info: bytes) -> bytes:
    """RFC 5869 extract and expand to two SHA-256 blocks."""
    prk = hmac.digest(salt, master_key, "sha256")
    first = hmac.digest(prk, info + b"\x01", "sha256")
    return first + hmac.digest(prk, first + info + b"\x02", "sha256")


def _xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    stream = hashlib.shake_256(b"eprjphys/shake256-ctr/v1\x00" + key + nonce).digest(len(data))
    return np.bitwise_xor(np.frombuffer(stream, np.uint8), np.frombuffer(data, np.uint8)).tobytes()


def _tag(key: bytes, nonce: bytes, aad: bytes, data: bytes) -> bytes:
    mac = hmac.new(key, MAGIC_EPV1 + nonce + len(aad).to_bytes(8, "big"), "sha256")
    mac.update(aad)
    mac.update(len(data).to_bytes(8, "big"))
    mac.update(data)
    return mac.digest()


def is_sealed_bytes(data: bytes) -> bool:
    return len(data) >= 4 + NONCE_LEN + TAG_LEN and data.startswith(MAGIC_EPV1)


def seal_bytes(
    key: bytes, plaintext: bytes, *, aad: bytes = b"", context: bytes = b"default"
) -> bytes:
    if len(key) != 32:
        raise ValueError("Expected a 256-bit vault key")
    nonce = secrets.token_bytes(NONCE_LEN)
    keys = hkdf_sha256(key, salt=nonce, info=context)
    data = _xor(keys[:32], nonce, plaintext)
    return MAGIC_EPV1 + nonce + _tag(keys[32:], nonce, aad, data) + data


def open_bytes(key: bytes, blob: bytes, *, aad: bytes = b"", context: bytes = b"default") -> bytes:
    if len(key) != 32 or not is_sealed_bytes(blob):
        raise VaultDecryptionError("Invalid EPV1 envelope")
    nonce, tag, data = blob[4:28], blob[28:60], blob[60:]
    keys = hkdf_sha256(key, salt=nonce, info=context)
    if not hmac.compare_digest(tag, _tag(keys[32:], nonce, aad, data)):
        raise VaultDecryptionError("Vault authentication failed")
    return _xor(keys[:32], nonce, data)


@contextmanager
def local_client_scope(*, enabled: bool = True):
    """Local CLI/stdio clients can reopen the loopback vault, never replace a scoped key."""
    if (enabled and current_vault_key() is process_vault_key()
            and default_local_vault_key_path().is_file()):
        with vault_key_scope(load_or_create_local_vault_key()):
            yield
    else:
        yield


@contextmanager
def open_board_stream(path: Path, *, vault_key: bytes | None = None):
    """Read a regular or EPV1 board from a single open file, authenticating before use."""
    from io import BytesIO

    with path.open("rb") as stream:
        sealed = stream.read(4) == MAGIC_EPV1
        stream.seek(0)
        if not sealed:
            yield stream
            return
        plain = open_bytes(
            vault_key or current_vault_key(), stream.read(),
            aad=path.name.encode(), context=b"managed-board",
        )
    with BytesIO(plain) as decoded:
        yield decoded


def board_zip_source(path: Path):
    """Pass regular archives through, authenticate managed ZIPs in memory."""
    from io import BytesIO

    with path.open("rb") as stream:
        if stream.read(4) != MAGIC_EPV1:
            return path
        stream.seek(0)
        return BytesIO(open_bytes(
            current_vault_key(), stream.read(), aad=path.name.encode(), context=b"managed-board"
        ))


def blind_cache_id(vault_key: bytes, logical_key: str) -> str:
    return hmac.digest(vault_key, logical_key.encode(), "sha256").hex()


def vault_key_fingerprint(vault_key: bytes | None = None) -> str:
    return blind_cache_id(vault_key or current_vault_key(), "eprjphys/fingerprint/v1")


class EphemeralSecretBox:
    def __init__(self):
        self._key = secrets.token_bytes(32)

    def seal(self, data: bytes, *, aad: bytes) -> bytes:
        return seal_bytes(self._key, data, aad=aad, context=b"board-memory")

    def open(self, data: bytes, *, aad: bytes) -> bytes:
        return open_bytes(self._key, data, aad=aad, context=b"board-memory")
