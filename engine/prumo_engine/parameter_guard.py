"""Verifica integridade do snapshot dos parâmetros originais do Prumo."""
from __future__ import annotations

import hashlib
from pathlib import Path


def verify_snapshot(config_dir: Path) -> dict[str, str | bool]:
    source = config_dir / "original-parameters.json"
    checksum_file = config_dir / "original-parameters.sha256"
    if not source.is_file() or not checksum_file.is_file():
        return {"ok": False, "reason": "snapshot_or_checksum_missing"}
    parts = checksum_file.read_text(encoding="utf-8").split()
    if not parts:
        return {"ok": False, "reason": "invalid_checksum_file"}
    expected = parts[0].lower()
    actual = hashlib.sha256(source.read_bytes()).hexdigest()
    return {"ok": actual == expected, "expected": expected, "actual": actual,
            "reason": "verified" if actual == expected else "snapshot_changed"}
