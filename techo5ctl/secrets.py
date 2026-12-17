"""Fernet encryption at rest for device PSKs. Key file: DATA_DIR/secret.key (0600)."""
from __future__ import annotations

import os
import threading
from pathlib import Path

from cryptography.fernet import Fernet

_lock = threading.Lock()
_fernet: Fernet | None = None
_data_dir: Path | None = None


def init(data_dir: str | Path) -> None:
    """Point at a data directory and (re)load the key. Called by app.py; tests call it with a tmp dir."""
    global _fernet, _data_dir
    with _lock:
        _data_dir = Path(data_dir)
        _fernet = None
    _get()


def _get() -> Fernet:
    global _fernet, _data_dir
    with _lock:
        if _fernet is None:
            d = _data_dir or Path(os.environ.get("DATA_DIR", "/app/data"))
            d.mkdir(parents=True, exist_ok=True)
            path = d / "secret.key"
            if not path.exists():
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(Fernet.generate_key())
            else:
                os.chmod(path, 0o600)
            _fernet = Fernet(path.read_bytes().strip())
        return _fernet


def encrypt(plain: str) -> str:
    return _get().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    return _get().decrypt(token.encode()).decode()
