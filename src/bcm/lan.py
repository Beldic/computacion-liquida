"""BCM-WIRE/0.4. Un manifiesto y fragmentos binarios sobre TLS mutuo."""

from __future__ import annotations

import hashlib
import socket
import struct
import time
import uuid
from pathlib import Path
from typing import Any

from .codec import canonical_json_bytes
from .errors import BCMError, IntegrityError, RemoteRejectedError, WireProtocolError
from .snapshot import BlockSnapshot, verify_parent
from .store import store_snapshot
from .transport import (
    ReceivedTransfer,
    TransferReceipt,
    _require_exact_keys,
    _validate_content_hash,
    _validate_request_id,
    decode_document,
    receive_document,
    receive_exact,
    send_document,
)

CHUNK_SIZE = 65_536
MAX_BYTES = 16 * 1024 * 1024
CONTROL_BYTES = 32_768
_INDEX = struct.Struct("!I")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= MAX_BYTES:
        raise WireProtocolError(f"el límite LAN debe estar entre 1 y {MAX_BYTES} bytes")


def offer(snapshot: BlockSnapshot, purpose: str, limit: int) -> tuple[dict[str, Any], bytes]:
    validate_limit(limit)
    snapshot.verify()
    data = canonical_json_bytes(snapshot.to_document())
    if len(data) > limit:
        raise WireProtocolError("el snapshot excede el límite LAN")
    return {
        "type": "offer",
        "purpose": purpose,
        "request_id": uuid.uuid4().hex,
        "content_hash": snapshot.content_hash,
        "total_size": len(data),
        "root_hash": _digest(data),
        "chunks": [_digest(data[i:i + CHUNK_SIZE]) for i in range(0, len(data), CHUNK_SIZE)],
    }, data


def _validate_offer(
    document: object, purpose: str, limit: int, expected: str | None,
) -> dict[str, Any]:
    manifest = _require_exact_keys(
        document,
        {"type", "purpose", "request_id", "content_hash", "total_size", "root_hash", "chunks"},
        "oferta",
    )
    if manifest["type"] != "offer" or manifest["purpose"] != purpose:
        raise WireProtocolError("operación no autorizada para este receptor")
    _validate_request_id(manifest["request_id"])
    _validate_content_hash(manifest["content_hash"])
    _validate_content_hash(manifest["root_hash"])
    if expected is not None and manifest["content_hash"] != expected:
        raise IntegrityError("el snapshot no coincide con la autorización local")
    size, hashes = manifest["total_size"], manifest["chunks"]
    if type(size) is not int or not 1 <= size <= limit:
        raise WireProtocolError("tamaño total no permitido")
    if not isinstance(hashes, list) or len(hashes) != (size + CHUNK_SIZE - 1) // CHUNK_SIZE:
        raise WireProtocolError("cantidad de fragmentos incorrecta")
    for digest in hashes:
        _validate_content_hash(digest)
    return manifest


def _receive_chunks(channel: socket.socket, manifest: dict[str, Any]) -> BlockSnapshot:
    hashes = manifest["chunks"]
    size = manifest["total_size"]
    chunks: dict[int, bytes] = {}
    timeout = channel.gettimeout()
    if timeout is None:
        raise WireProtocolError("el canal LAN necesita un tiempo de espera")
    deadline = time.monotonic() + timeout

    def read(length: int) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise WireProtocolError("tiempo agotado para completar los fragmentos")
        channel.settimeout(remaining)
        return receive_exact(channel, length)

    try:
        for _ in hashes:
            (index,) = _INDEX.unpack(read(_INDEX.size))
            if index >= len(hashes) or index in chunks:
                raise WireProtocolError("índice de fragmento incorrecto o duplicado")
            chunk = read(min(CHUNK_SIZE, size - index * CHUNK_SIZE))
            if _digest(chunk) != hashes[index]:
                raise IntegrityError(f"fragmento {index} alterado")
            chunks[index] = chunk
    finally:
        channel.settimeout(timeout)

    data = b"".join(chunks[i] for i in range(len(hashes)))
    if _digest(data) != manifest["root_hash"]:
        raise IntegrityError("root_hash incorrecto")
    snapshot = BlockSnapshot.from_document(decode_document(data))
    if snapshot.content_hash != manifest["content_hash"]:
        raise IntegrityError("el contenido no coincide con la oferta")
    return snapshot


def _response(channel: socket.socket, manifest: dict[str, Any], stage: str) -> bool:
    message = receive_document(channel, max_frame_bytes=CONTROL_BYTES)
    if not isinstance(message, dict) or message.get("request_id") != manifest["request_id"]:
        raise WireProtocolError("respuesta sin correlación")
    if message.get("type") == "rejected":
        raise RemoteRejectedError("rejected", "el nodo rechazó la transferencia")
    expected = {"type": stage, "request_id": manifest["request_id"],
                "content_hash": manifest["content_hash"]}
    if stage == "stored":
        if type(message.get("stored")) is not bool:
            raise WireProtocolError("stored debe ser booleano")
        expected["stored"] = message["stored"]
    if message != expected:
        raise WireProtocolError(f"respuesta {stage} incorrecta")
    return message.get("stored", False)


def transmit(
    channel: socket.socket, snapshot: BlockSnapshot, limit: int, *, purpose: str = "store",
) -> TransferReceipt:
    manifest, data = offer(snapshot, purpose, limit)
    send_document(channel, manifest, max_frame_bytes=CONTROL_BYTES)
    _response(channel, manifest, "accept")
    for i, start in enumerate(range(0, len(data), CHUNK_SIZE)):
        channel.sendall(_INDEX.pack(i) + data[start:start + CHUNK_SIZE])
    stored = _response(channel, manifest, "stored")
    return TransferReceipt(manifest["request_id"], snapshot.content_hash, stored)


def collect(
    channel: socket.socket, inbox: Path, limit: int, *,
    purpose: str = "store", expected: str | None = None,
    parent: BlockSnapshot | None = None,
) -> tuple[ReceivedTransfer, BlockSnapshot]:
    validate_limit(limit)
    request_id = None
    try:
        document = receive_document(channel, max_frame_bytes=CONTROL_BYTES)
        if isinstance(document, dict):
            request_id = _validate_request_id(document.get("request_id"))
        manifest = _validate_offer(document, purpose, limit, expected)
        reference = {"request_id": request_id, "content_hash": manifest["content_hash"]}
        send_document(channel, {"type": "accept", **reference})
        snapshot = _receive_chunks(channel, manifest)
        if parent is not None:
            verify_parent(snapshot, parent)
            delta = snapshot.state.executed_total - parent.state.executed_total
            if not 1 <= delta <= parent.limits.max_instructions_per_quantum:
                raise IntegrityError("el contador no corresponde a un quantum de ejecución")
        path, stored = store_snapshot(snapshot, inbox)
        host, port = channel.getpeername()
        send_document(channel, {"type": "stored", **reference, "stored": stored})
        return ReceivedTransfer(
            manifest["request_id"], snapshot.content_hash, snapshot.block_id,
            snapshot.generation, stored, path, f"{host}:{port}",
        ), snapshot
    except (BCMError, OSError):
        try:
            send_document(channel, {"type": "rejected", "request_id": request_id})
        except (BCMError, OSError):
            pass
        raise
