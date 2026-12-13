"""Almacén local inmutable. Los snapshots son el registro de genealogías."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from .codec import canonical_json_bytes, load_json_file
from .errors import IntegrityError
from .snapshot import BlockSnapshot, verify_parent


def publish_once(target: Path, document: object) -> bool:
    """Publica sin sobrescribir ni exponer escrituras parciales (NTFS, ext4)."""
    data = canonical_json_bytes(document) + b"\n"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # rename en Windows falla si el destino existe. En POSIX lo sustituye.
            if os.name == "nt":
                temporary.rename(target)
            else:
                os.link(temporary, target)
        except FileExistsError:
            if target.is_symlink() or target.read_bytes() != data:
                raise IntegrityError(f"registro previo incompatible en {target.name}")
            return False
        return True
    finally:
        temporary.unlink(missing_ok=True)


def store_snapshot(snapshot: BlockSnapshot, inbox: Path) -> tuple[Path, bool]:
    snapshot.verify()
    target = inbox / f"{snapshot.content_hash}.snapshot.json"
    return target, publish_once(target, snapshot.to_document())


def history(inbox: Path) -> list[dict[str, Any]]:
    """Comprueba hashes y relaciones presentes, incluso si llegaron a destiempo."""
    if not inbox.is_dir():
        raise FileNotFoundError(f"no existe el almacén {inbox}")
    snapshots = {}
    for path in inbox.glob("*.snapshot.json"):
        snapshot = BlockSnapshot.from_document(load_json_file(path))
        if path.name != f"{snapshot.content_hash}.snapshot.json" or path.is_symlink():
            raise IntegrityError(f"ruta incompatible con el contenido de {path.name}")
        snapshots[snapshot.content_hash] = snapshot

    rows = []
    for item in sorted(
        snapshots.values(), key=lambda s: (s.block_id, s.generation, s.content_hash),
    ):
        relation = "genesis"
        if item.parent_hash is not None:
            parent = snapshots.get(item.parent_hash)
            if parent is None:
                relation = "missing"
            else:
                verify_parent(item, parent)
                relation = "verified"
        rows.append({
            "id": item.block_id, "generation": item.generation,
            "content_hash": item.content_hash, "parent_hash": item.parent_hash,
            "parent": relation, "pc": item.state.pc, "halted": item.state.halted,
        })
    return rows
