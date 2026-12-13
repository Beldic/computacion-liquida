"""Interfaz de consola del intérprete BCM."""

from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import sys
from pathlib import Path
from typing import Sequence

from .codec import load_json_file, write_canonical_json_file
from . import lan
from .errors import BCMError, ExecutionError
from .identity import PROTOCOL, Node, create_identity, exchange, pair
from .migration import DEMO_YIELD, migrate, start_demo, work
from .model import BCMBlock
from .service import serve
from .snapshot import BlockSnapshot, create_snapshot, verify_parent
from .store import history
from .transport import (
    DEFAULT_HOST,
    DEFAULT_MAX_FRAME_BYTES,
    DEFAULT_PORT,
    DEFAULT_TIMEOUT,
    WIRE_PROTOCOL,
    _validate_content_hash,
    _validate_frame_limit,
    _validate_timeout,
    create_listener,
    receive_local,
    send_snapshot,
)
from .validator import validate_block
from .vm import RunEvent, VirtualMachine


def load_block(path: Path) -> BCMBlock:
    document = load_json_file(path)
    block = BCMBlock.from_document(document)
    validate_block(block)
    return block


def load_snapshot(path: Path) -> BlockSnapshot:
    return BlockSnapshot.from_document(load_json_file(path))


def _run_command(args: argparse.Namespace) -> int:
    block = load_block(args.path)
    vm = VirtualMachine()
    events: list[dict[str, object]] = []

    for cycle in range(1, args.max_cycles + 1):
        result = vm.run(block, quantum=args.quantum)
        events.append(
            {
                "cycle": cycle,
                "event": result.event.value,
                "executed": result.executed,
                "pc": result.pc,
            }
        )

        if result.event is RunEvent.HALTED or not args.until_halt:
            break
    else:
        raise ExecutionError(
            f"la ejecución superó el máximo de {args.max_cycles} ciclos"
        )

    output = {
        "events": events,
        "document": block.to_document(),
    }
    if args.output_block is not None:
        write_canonical_json_file(
            args.output_block,
            block.to_document(),
            overwrite=args.force,
        )
    print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _inspect_command(args: argparse.Namespace) -> int:
    block = load_block(args.path)
    summary = {
        "protocol": "BCM/0.1",
        "id": block.block_id,
        "generation": block.generation,
        "owner": block.owner,
        "instructions": len(block.code),
        "pc": block.state.pc,
        "stack_items": len(block.state.stack),
        "heap_cells": len(block.state.heap),
        "halted": block.state.halted,
        "capabilities": sorted(block.capabilities),
        "limits": block.limits.to_dict(),
        "valid": True,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _checkpoint_command(args: argparse.Namespace) -> int:
    block = load_block(args.path)
    parent = load_snapshot(args.parent) if args.parent is not None else None
    snapshot = create_snapshot(block, parent=parent)
    write_canonical_json_file(
        args.output,
        snapshot.to_document(),
        overwrite=args.force,
    )
    summary = {
        "snapshot_format": snapshot.SNAPSHOT_FORMAT,
        "id": snapshot.block_id,
        "generation": snapshot.generation,
        "parent_hash": snapshot.parent_hash,
        "content_hash": snapshot.content_hash,
        "output": str(args.output),
        "valid": True,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _verify_command(args: argparse.Namespace) -> int:
    snapshot = load_snapshot(args.path)
    if args.parent is not None:
        verify_parent(snapshot, load_snapshot(args.parent))
    summary = {
        "snapshot_format": snapshot.SNAPSHOT_FORMAT,
        "id": snapshot.block_id,
        "generation": snapshot.generation,
        "parent_hash": snapshot.parent_hash,
        "content_hash": snapshot.content_hash,
        "parent_verified": args.parent is not None,
        "valid": True,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _restore_command(args: argparse.Namespace) -> int:
    snapshot = load_snapshot(args.path)
    block = snapshot.thaw()
    write_canonical_json_file(
        args.output,
        block.to_document(),
        overwrite=args.force,
    )
    summary = {
        "id": block.block_id,
        "generation": block.generation,
        "content_hash": snapshot.content_hash,
        "output": str(args.output),
        "restored": True,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _send_command(args: argparse.Namespace) -> int:
    snapshot = load_snapshot(args.path)
    if args.lan:
        node = Node(args.lan, server=False)
        with node.connect(args.host, args.port, args.timeout) as channel:
            receipt = lan.transmit(channel, snapshot, args.max_frame_bytes)
    else:
        receipt = send_snapshot(
            snapshot,
            host=args.host,
            port=args.port,
            timeout=args.timeout,
            max_frame_bytes=args.max_frame_bytes,
        )
    summary = {
        "wire_protocol": PROTOCOL if args.lan else WIRE_PROTOCOL,
        "request_id": receipt.request_id,
        "content_hash": receipt.content_hash,
        "stored": receipt.stored,
        "accepted": True,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _init_command(args: argparse.Namespace) -> int:
    digest = create_identity(args.directory)
    print(json.dumps({"public": str(args.directory / "node.crt"), "sha256": digest}))
    return 0


def _history_command(args: argparse.Namespace) -> int:
    print(json.dumps(history(args.inbox), indent=2))
    return 0


def _pair_command(args: argparse.Namespace) -> int:
    expected = _validate_content_hash(args.sha256.lower())
    if args.certificate:
        digest = pair(args.directory, args.certificate, expected)
    else:
        digest = exchange(
            args.directory, args.listen or args.connect, args.port, expected,
            listen=bool(args.listen),
        )
    print(json.dumps({"peer_sha256": digest}))
    return 0


def _migrate_command(args: argparse.Namespace) -> int:
    node = Node(args.lan, server=False)
    snapshot = start_demo(node.directory / "inbox") if args.demo else load_snapshot(args.path)
    with node.connect(args.host, args.port, args.timeout) as channel:
        report = migrate(node, channel, snapshot, args.max_frame_bytes, demo=args.demo)
    print(json.dumps(report, indent=2))
    return 0


def _receive_command(args: argparse.Namespace) -> int:
    node = Node(args.lan, server=True) if args.lan else None
    protocol = PROTOCOL if node else WIRE_PROTOCOL
    worker = args.command == "worker"
    if worker:
        approved = DEMO_YIELD if args.demo else _validate_content_hash(args.approve)

    def handle(raw: socket.socket) -> None:
        try:
            if node:
                with node.secure(raw, args.timeout) as channel:
                    if worker:
                        result = work(
                            node, channel, approved, args.max_frame_bytes, demo=args.demo,
                        )
                        print(json.dumps(result), flush=True)
                        return
                    transfer, _ = lan.collect(channel, args.inbox, args.max_frame_bytes)
            else:
                transfer = receive_local(raw, args.inbox, args.timeout, args.max_frame_bytes)
        except (BCMError, OSError) as exc:
            if not args.serve:
                raise
            print(json.dumps({"accepted": False, "error": str(exc)[:512]}),
                  file=sys.stderr, flush=True)
            return
        summary = {
            "wire_protocol": protocol,
            "request_id": transfer.request_id,
            "content_hash": transfer.content_hash,
            "id": transfer.block_id,
            "generation": transfer.generation,
            "stored": transfer.stored,
            "path": str(transfer.path),
            "peer": transfer.peer,
            "accepted": True,
            "executed": False,
        }
        print(json.dumps(summary), flush=True)

    bind = node.listen if node else create_listener
    with bind(args.host, args.port) as listener:
        bound_host, bound_port = listener.getsockname()
        print(
            f"{protocol} escuchando en {bound_host}:{bound_port}",
            file=sys.stderr,
            flush=True,
        )
        serve(listener, handle, timeout=args.timeout, continuous=args.serve)
    return 0


def _add_output_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", "-o", type=Path, required=True)
    parser.add_argument(
        "--force",
        action="store_true",
        help="permite sustituir el archivo de salida",
    )


def _add_transport_arguments(
    parser: argparse.ArgumentParser,
    *,
    receive: bool = False,
    require_lan: bool = False,
) -> None:
    parser.add_argument("--lan", type=Path, required=require_lan, metavar="NODO",
                        help="directorio con node.key, node.crt y peer.crt para TLS mutuo")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--timeout",
        type=float,
        default=(120.0 if require_lan else 30.0) if receive else DEFAULT_TIMEOUT,
        help="segundos máximos de espera",
    )
    parser.add_argument(
        "--max-frame-bytes",
        type=int,
        default=DEFAULT_MAX_FRAME_BYTES,
        help="tamaño máximo del mensaje en bytes",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bcm",
        description="Intérprete experimental de Computación Líquida",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser(
        "inspect", help="valida y resume un documento BCM"
    )
    inspect_parser.add_argument("path", type=Path)
    inspect_parser.set_defaults(handler=_inspect_command)

    run_parser = subparsers.add_parser("run", help="ejecuta un documento BCM")
    run_parser.add_argument("path", type=Path)
    run_parser.add_argument(
        "--quantum",
        type=int,
        default=None,
        help="presupuesto por ciclo; no puede exceder el límite del bloque",
    )
    run_parser.add_argument(
        "--until-halt",
        action="store_true",
        help="reanuda localmente después de YIELD o de agotar el quantum",
    )
    run_parser.add_argument(
        "--max-cycles",
        type=int,
        default=1_000,
        help="protección frente a programas que no terminan",
    )
    run_parser.add_argument(
        "--output-block",
        type=Path,
        default=None,
        help="guarda el estado resultante como documento BCM canónico",
    )
    run_parser.add_argument(
        "--force",
        action="store_true",
        help="permite sustituir --output-block",
    )
    run_parser.set_defaults(handler=_run_command)

    checkpoint_parser = subparsers.add_parser(
        "checkpoint", help="congela un bloque como snapshot verificable"
    )
    checkpoint_parser.add_argument("path", type=Path)
    checkpoint_parser.add_argument(
        "--parent",
        type=Path,
        default=None,
        help="snapshot progenitor de la nueva generación",
    )
    _add_output_arguments(checkpoint_parser)
    checkpoint_parser.set_defaults(handler=_checkpoint_command)

    verify_parser = subparsers.add_parser(
        "verify", help="verifica la integridad y, opcionalmente, la filiación"
    )
    verify_parser.add_argument("path", type=Path)
    verify_parser.add_argument("--parent", type=Path, default=None)
    verify_parser.set_defaults(handler=_verify_command)

    restore_parser = subparsers.add_parser(
        "restore", help="reconstruye un bloque mutable desde un snapshot"
    )
    restore_parser.add_argument("path", type=Path)
    _add_output_arguments(restore_parser)
    restore_parser.set_defaults(handler=_restore_command)

    send_parser = subparsers.add_parser(
        "send", help="transmite un snapshot por loopback o por LAN con TLS"
    )
    send_parser.add_argument("path", type=Path)
    _add_transport_arguments(send_parser)
    send_parser.set_defaults(handler=_send_command)

    receive_parser = subparsers.add_parser(
        "receive", help="recibe y almacena un snapshot sin ejecutarlo"
    )
    receive_parser.add_argument(
        "--inbox",
        type=Path,
        required=True,
        help="directorio de snapshots aceptados",
    )
    _add_transport_arguments(receive_parser, receive=True)
    receive_parser.add_argument("--serve", action="store_true",
                                help="recibir continuamente hasta Ctrl+C")
    receive_parser.set_defaults(handler=_receive_command)

    init = subparsers.add_parser("init-node", help="crea una identidad TLS nueva")
    init.add_argument("directory", type=Path)
    init.set_defaults(handler=_init_command)

    pairing = subparsers.add_parser("pair", help="comprueba y guarda el certificado del otro nodo")
    pairing.add_argument("directory", type=Path)
    partner = pairing.add_mutually_exclusive_group(required=True)
    partner.add_argument("--certificate", type=Path, help="certificado público del otro nodo")
    partner.add_argument("--listen", metavar="IP", help="espera en la IP local durante 120 s")
    partner.add_argument("--connect", metavar="IP", help="conecta a la IP del otro nodo")
    pairing.add_argument("--port", type=int, default=DEFAULT_PORT)
    pairing.add_argument("--sha256", required=True, help="huella indicada por init-node")
    pairing.set_defaults(handler=_pair_command)

    lineage = subparsers.add_parser("history", help="verifica el registro de generaciones")
    lineage.add_argument("--inbox", type=Path, required=True)
    lineage.set_defaults(handler=_history_command)

    origin = subparsers.add_parser("migrate", help="cede un quantum y recibe el resultado")
    source = origin.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="suspende la suma 2 + 2")
    source.add_argument("--path", type=Path, help="snapshot autorizado en el destino")
    _add_transport_arguments(origin, require_lan=True)
    origin.set_defaults(handler=_migrate_command)

    worker = subparsers.add_parser("worker", help="autoriza un único quantum por hash")
    approval = worker.add_mutually_exclusive_group(required=True)
    approval.add_argument("--demo", action="store_true", help="solo acepta el ejemplo 2 + 2")
    approval.add_argument("--approve", metavar="SHA256", help="content_hash autorizado")
    _add_transport_arguments(worker, receive=True, require_lan=True)
    worker.set_defaults(handler=_receive_command, serve=False)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if hasattr(args, "lan"):
            _validate_timeout(args.timeout)
            if args.lan:
                lan.validate_limit(args.max_frame_bytes)
            else:
                _validate_frame_limit(args.max_frame_bytes)
        return args.handler(args)
    except KeyboardInterrupt:
        return 130
    except (BCMError, OSError, sqlite3.Error) as exc:
        print(f"BCM error: {exc}", file=sys.stderr)
        return 2
