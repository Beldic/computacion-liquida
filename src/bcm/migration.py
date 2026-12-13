"""Cesión de un quantum entre dos nodos explícitamente emparejados."""

from __future__ import annotations

import socket
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from .codec import canonical_json_bytes, loads_json
from .errors import IntegrityError, ResourceLimitError, WireProtocolError
from .identity import Node
from .isa import Opcode
from .lan import CONTROL_BYTES, MAX_BYTES, collect, transmit
from .model import BCMBlock, Instruction, Limits
from .snapshot import BlockSnapshot, create_snapshot, verify_parent
from .store import store_snapshot
from .transport import receive_document, send_document
from .vm import RunEvent, VirtualMachine

# Vectores independientes publicados en examples/. El worker solo autoriza B1.
DEMO_YIELD = "d8a29789aadaaf22be87678ea65aa876c32d6ff630a8bdd2b3a62bb029e49c12"
DEMO_FINAL = "114f2b76130241cb1c2a895438c2699b24df1ef67a5727613d34621ececdd7af"


def demo_genesis() -> BlockSnapshot:
    return create_snapshot(BCMBlock(
        block_id="ejemplo-suma-2-2", generation=0, owner="local",
        code=(
            Instruction(Opcode.PUSH, (2,)), Instruction(Opcode.PUSH, (2,)),
            Instruction(Opcode.YIELD), Instruction(Opcode.ADD),
            Instruction(Opcode.STORE, (0,)), Instruction(Opcode.HALT),
        ),
        limits=Limits(10_000, 1024, 1024, 16),
    ))


def start_demo(inbox: Path) -> BlockSnapshot:
    genesis = demo_genesis()
    block = genesis.thaw()
    event = VirtualMachine().run(block)
    yielded = create_snapshot(block, parent=genesis)
    if event.event != RunEvent.YIELDED or yielded.content_hash != DEMO_YIELD:
        raise IntegrityError("el estado suspendido difiere del ejemplo de referencia")
    store_snapshot(genesis, inbox)
    store_snapshot(yielded, inbox)
    return yielded


def _check_input(snapshot: BlockSnapshot) -> None:
    if snapshot.state.halted or snapshot.capabilities:
        raise WireProtocolError("la migración requiere un bloque activo sin capacidades")


def _run_quantum(parent: BlockSnapshot) -> BlockSnapshot:
    block = parent.thaw()
    VirtualMachine().run(block)
    # DUP y LOAD pueden repetir muchas veces una misma cadena por referencia.
    # Acotar antes de materializar el JSON de salida.
    size = 0
    for values in (block.state.stack, block.state.heap.values(), block.state.registers.values()):
        for value in values:
            size += len(canonical_json_bytes(value)) + 1
            if size > MAX_BYTES:
                raise ResourceLimitError("el estado de salida excede el límite LAN")
    result = create_snapshot(block, parent=parent)
    if len(canonical_json_bytes(result.to_document())) > MAX_BYTES:
        raise ResourceLimitError("el resultado excede el límite LAN")
    return result


def _assignment(node: Node, snapshot: BlockSnapshot) -> dict[str, str]:
    return {
        "type": "commit",
        "content_hash": snapshot.content_hash,
        "origin": node.peer_id if node.server else node.local_id,
        "worker": node.local_id if node.server else node.peer_id,
    }


def _register(
    node: Node, snapshot: BlockSnapshot,
) -> tuple[BlockSnapshot | None, bool]:
    """Fijar un único destino. El worker serializa los reintentos del mismo BCM."""
    assignment = _assignment(node, snapshot)
    identity = (snapshot.block_id, str(snapshot.generation))
    binding = canonical_json_bytes(assignment)
    with closing(sqlite3.connect(node.directory / "transfers.sqlite3")) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS transfers (
                    block_id TEXT, generation TEXT, binding BLOB NOT NULL,
                    result TEXT, PRIMARY KEY (block_id, generation)
                )
            """)
            db.execute(
                "INSERT OR IGNORE INTO transfers VALUES (?, ?, ?, NULL)",
                (*identity, binding),
            )
            previous, cached = db.execute(
                "SELECT binding, result FROM transfers WHERE block_id=? AND generation=?",
                identity,
            ).fetchone()
            if previous != binding:
                raise IntegrityError("la generación ya tiene otra cesión registrada")
            if not node.server:
                return None, False
            if cached is not None:
                result = BlockSnapshot.from_document(loads_json(cached))
                verify_parent(result, snapshot)
                return result, True
            result = _run_quantum(snapshot)
            db.execute(
                "UPDATE transfers SET result=? WHERE block_id=? AND generation=?",
                (canonical_json_bytes(result.to_document()).decode(), *identity),
            )
            return result, False


def _report(parent: BlockSnapshot, result: BlockSnapshot, inbox: Path) -> dict[str, Any]:
    return {
        "id": result.block_id, "generation": result.generation,
        "parent_hash": parent.content_hash, "content_hash": result.content_hash,
        "pc_start": parent.state.pc, "pc": result.state.pc,
        "executed": result.state.executed_total - parent.state.executed_total,
        "halted": result.state.halted, "heap": dict(result.state.heap),
        "path": str(inbox / f"{result.content_hash}.snapshot.json"),
    }


def migrate(
    node: Node, channel: socket.socket, snapshot: BlockSnapshot, limit: int,
    *, demo: bool = False,
) -> dict[str, Any]:
    """A registra la decisión antes de enviar COMMIT. Reintenta con el mismo B."""
    _check_input(snapshot)
    inbox = node.directory / "inbox"
    store_snapshot(snapshot, inbox)
    receipt = transmit(channel, snapshot, limit, purpose="migrate")
    _register(node, snapshot)
    commit = {**_assignment(node, snapshot), "request_id": receipt.request_id}
    send_document(channel, commit)
    _, result = collect(
        channel, inbox, limit, purpose="result", parent=snapshot,
        expected=DEMO_FINAL if demo else None,
    )
    report = _report(snapshot, result, inbox)
    if demo:
        report.update({
            "reference_match": True, "stack_at_yield": snapshot.state.stack,
            "origin_executed": snapshot.state.executed_total,
        })
    return report


def work(
    node: Node, channel: socket.socket, approved: str, limit: int, *, demo: bool = False,
) -> dict[str, Any]:
    """B requiere autorización local por hash y COMMIT de A en la misma sesión."""
    inbox = node.directory / "inbox"
    genesis = demo_genesis() if demo else None
    transfer, snapshot = collect(
        channel, inbox, limit, purpose="migrate", expected=approved, parent=genesis,
    )
    _check_input(snapshot)
    if genesis is not None:
        store_snapshot(genesis, inbox)
    commit = receive_document(channel, max_frame_bytes=CONTROL_BYTES)
    if commit != {**_assignment(node, snapshot), "request_id": transfer.request_id}:
        raise WireProtocolError("cesión sin COMMIT válido")
    result, reused = _register(node, snapshot)
    if result is None:
        raise WireProtocolError("solo el nodo trabajador puede continuar la ejecución")
    store_snapshot(result, inbox)
    transmit(channel, result, limit, purpose="result")
    return {**_report(snapshot, result, inbox), "reused": reused}
