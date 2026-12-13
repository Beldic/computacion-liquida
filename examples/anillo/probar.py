"""Anillo BCM de cuatro nodos. Ejecutar desde la raíz de la copia de trabajo."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time

from nodo import (
    LIMIT, LOOPBACK, PORT, ROOT, TIMEOUT, VECTORS, addresses, bind_peer,
    public, require, revision, saved,
)
from bcm.codec import load_json_file, loads_json
from bcm.identity import Node
from bcm.isa import Opcode
from bcm.lan import collect
from bcm.migration import migrate
from bcm.model import BCMBlock, Instruction
from bcm.snapshot import create_snapshot, verify_parent
from bcm.store import history, store_snapshot
from bcm.vm import VirtualMachine


def command(role, lab, hosts, user):
    if lab:
        return [sys.executable, "-u", str(Path(__file__).with_name("nodo.py")),
                role, "--local", str(lab / role)]
    # OpenSSH gestiona la autenticación en la consola. La orden remota es fija.
    return [
        "ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
        "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
        *(["-l", user] if user else []), hosts[role],
        "cd ~/bcm-lan && python3 -u examples/anillo/nodo.py " + role,
    ]


class Peer:
    """Reserva stdout para control y conserva stderr para diagnósticos de SSH."""

    def __init__(self, role, args):
        self.role = role
        self.lines = queue.Queue()
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     cwd=ROOT, text=True, encoding="utf-8")
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        try:
            for line in self.proc.stdout:
                self.lines.put(line)
        finally:
            self.lines.put(None)

    def get(self, event, timeout=80):
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"{self.role} no respondió en la etapa {event}") from None
        require(line is not None, f"{self.role} cerró la conexión durante {event}")
        data = loads_json(line)
        if data.get("event") == "error":
            raise RuntimeError(f'{self.role}: {data["message"]}')
        require(data.get("event") == event, f"{self.role} respondió fuera de orden")
        return data

    def send(self, data):
        self.proc.stdin.write(json.dumps(data) + "\n")
        self.proc.stdin.flush()

    def close(self):
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        self.reader.join(timeout=2)
        self.proc.stdout.close()


def start(folder, variant):
    code = (Instruction(Opcode.PUSH, (2,)), Instruction(Opcode.YIELD),
            Instruction(Opcode.PUSH, (2,)), Instruction(Opcode.YIELD),
            Instruction(Opcode.ADD), Instruction(Opcode.YIELD),
            Instruction(Opcode.STORE, (0,)), Instruction(Opcode.HALT))
    initial = create_snapshot(BCMBlock("anillo-suma-4-" + variant, 0, "local", code))
    block = initial.thaw()
    VirtualMachine().run(block)
    first = create_snapshot(block, parent=initial)
    require((initial.content_hash, first.content_hash) == VECTORS[variant][:2], "B0 o B1 incorrecto")
    store_snapshot(initial, folder)
    store_snapshot(first, folder)
    return first


def recover(previous, folder, hashes):
    parent = None
    for digest in hashes[:3]:
        value = saved(previous, digest)
        if parent is not None:
            verify_parent(value, parent)
        store_snapshot(value, folder)
        parent = value
    return parent


def verify(folder, hashes):
    rows = history(folder)
    require(tuple(r["content_hash"] for r in rows) == hashes, "faltan estados o variante incorrecta")
    require([r["parent"] for r in rows] == ["genesis"] + 4 * ["verified"], "cadena incompleta")
    final = saved(folder, hashes[4])
    require(final.state.halted and dict(final.state.heap) == {0: 4}, "HALT o memoria incorrectos")
    for row in rows:
        print(f'B{row["generation"]}  pc={row["pc"]}  {row["content_hash"]}')


def run(stack, opts, lab, hosts, folder, previous=None, stop=False):
    variant = "v2" if opts.vuelta else "v1"
    hashes = VECTORS[variant]
    print("Bloque anillo-suma-4-" + variant, flush=True)
    second = recover(previous, folder, hashes) if previous else None
    base = lab / "A" if lab else ROOT / ".bcm"
    ab, da = base / "windows", base / "ring-da"
    with_b = not previous and (lab is not None or opts.mac_ssh)
    if not with_b:
        bind_peer(ab, None)
    client, back = public(ab), public(da)
    expected_rev = None if lab else revision()
    peers, hello = {}, {}
    for role in ("DCB" if with_b else "DC"):
        print(f"Preparando {role}", flush=True)
        peer = peers[role] = Peer(role, command(role, lab, hosts, opts.usuario))
        stack.callback(peer.close)
        info = hello[role] = peer.get("hello", 240)
        require(info["role"] == role and info["revision"] == expected_rev,
                f"comprueba el rol, el commit y los fuentes de {role}")
    link = {
        "D": dict(incoming=hello["C"]["outgoing"], outgoing=back),
        "C": dict(outgoing=hello["D"]["incoming"]),
    }
    if with_b:
        bind_peer(ab, hello["B"]["incoming"])
        link["C"]["incoming"] = hello["B"]["outgoing"]
        link["B"] = dict(incoming=client, outgoing=hello["C"]["incoming"])
    bind_peer(da, hello["D"]["outgoing"])
    origin, receiver = Node(ab, server=False), Node(da, server=False)
    if not with_b and not previous:
        input(f"Inicia B en modo manual ({variant}). Pulsa Intro cuando indique que está listo. ")

    started = time.monotonic()
    ports = {"B": PORT["AB"]}
    for role, peer in peers.items():
        if role == "B":
            link[role]["next_port"] = ports["C"]
        peer.send(dict(variant=variant, hosts=hosts, resume=bool(previous), stop=stop, **link[role]))
        ready = peer.get("ready")
        if "port" in ready:
            ports[role] = ready["port"]

    if previous is None:
        first = start(folder, variant)
        with origin.connect(hosts["B"], ports["B"], TIMEOUT) as channel:
            print("A → B", channel.version(), flush=True)
            report = migrate(origin, channel, first, LIMIT)
        require(report["content_hash"] == hashes[2], "B2 inesperado")
        second = saved(ab / "inbox", hashes[2])
        verify_parent(second, first)
        store_snapshot(second, folder)

    for role in ("BCD" if with_b else "CD"):
        if role == "C" and previous:
            require(peers["C"].get("saved")["result"] == hashes[3], "B3 de C inesperado")
            print("Reanudación desde B3 guardado en C", flush=True)
            continue
        if role == "D":
            if stop:
                for key in "CD":
                    peers[key].get("stopped")
                require(peers["B"].get("done")["result"] == hashes[3], "falta confirmar B3")
                print("Corte simulado después de B3", flush=True)
                return
            port = peers["C"].get("waiting")["port"]
            peers["D"].send({"action": "fetch", "port": port})
        status = peers[role].get("work")
        i = "ABCD".index(role) + 1
        require(status["result"] == hashes[i], f"resultado imprevisto en {role}")
        mode = "reutilizado" if status["reused"] else "nuevo"
        print(f'{role} produjo B{i} ({mode}, {status["tls"]})', flush=True)

    port = peers["D"].get("return")["port"]
    with receiver.connect(hosts["D"], port, TIMEOUT) as channel:
        print("D → A", channel.version(), flush=True)
        value = second
        for digest in hashes[3:]:
            _, value = collect(channel, folder, LIMIT, purpose="result", expected=digest, parent=value)
    for role, peer in peers.items():
        expected = hashes[3] if role == "B" else hashes[4]
        require(peer.get("done")["result"] == expected, f"acuse incorrecto de {role}")
        require(peer.proc.wait(timeout=10) == 0, f"error al cerrar {role}")
    verify(folder, hashes)
    elapsed = time.monotonic() - started
    mode = "LOCAL" if lab else "LAN"
    detail = "reanudación C → D → A" if previous else "vuelta A → B → C → D → A"
    print(f"OK {mode}  {detail}  HALT  memoria[0]=4  {elapsed:.3f} s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--local", action="store_true", help="cuatro procesos temporales en loopback")
    mode.add_argument("--lan", type=Path, help="fichero privado con las IP de A, B, C y D")
    mode.add_argument("--verificar", type=Path, help="comprobar una carpeta de cinco estados sin red")
    parser.add_argument("--vuelta", action="store_true", help="seleccionar el bloque independiente v2")
    parser.add_argument("--simular-corte", action="store_true", help="cortar tras B3 y reanudar en local")
    parser.add_argument("--usuario", help="usuario SSH opcional, también configurable en OpenSSH")
    parser.add_argument("--mac-ssh", action="store_true", help="coordinar B por SSH en lugar del modo manual")
    parser.add_argument("--reanudar", type=Path, help="carpeta previa de A con B0, B1 y B2")
    opts = parser.parse_args()
    if opts.usuario is not None and not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]*", opts.usuario):
        parser.error("nombre de usuario no válido")
    if (opts.usuario or opts.mac_ssh or opts.reanudar) and not opts.lan:
        parser.error("--usuario, --mac-ssh y --reanudar son opciones LAN")
    if opts.simular_corte and not opts.local:
        parser.error("--simular-corte solo está disponible con --local")
    if opts.verificar:
        verify(opts.verificar, VECTORS["v2" if opts.vuelta else "v1"])
        print("OK ARCHIVOS  B0-B4  HALT  memoria[0]=4")
        return
    with ExitStack() as stack:
        previous = opts.reanudar
        if opts.local:
            lab = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            hosts = LOOPBACK
            folder = lab / "estados"
            if opts.simular_corte:
                previous = lab / "parcial"
                with ExitStack() as first:
                    run(first, opts, lab, hosts, previous, stop=True)
        else:
            lab = None
            hosts = addresses(load_json_file(opts.lan))
            folder = ROOT / ".bcm/anillo" / datetime.now().strftime("lan-%Y%m%d-%H%M%S-%f") / "estados"
            folder.mkdir(mode=0o700, parents=True)
            print("Estados en", folder, flush=True)
        run(stack, opts, lab, hosts, folder, previous)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print(f"DETENIDO  {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
