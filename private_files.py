"""Atomic writes for local files that may hold credentials."""

import os
import tempfile
from pathlib import Path


def write_private_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".swm-", dir=path.parent)
    candidate = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
        os.replace(candidate, path)
    finally:
        candidate.unlink(missing_ok=True)
