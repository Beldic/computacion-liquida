"""Una etapa del ejemplo BCM de cuatro nodos. Control por JSON, datos por BCM."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from bcm.cli import load_snapshot
from bcm.codec import load_json_file, loads_json
from bcm.identity import Node, check_address, create_identity, fingerprint, pair
from bcm.lan import transmit
from bcm.migration import migrate, work
from bcm.snapshot import verify_parent

# Solo estados de la suma del piloto. Las huellas identifican bloques, no equipos.
VECTORS = {
    "v1": (
        "f5c4f4fbd5d7d21a0ad4d30fc8f9945864a243c386fca16036781a11c251f84a",
        "6372fbecbbb47b05a995d160b2431b5e01c23fa9307342fe50a588c7e6bcf51f",
        "36f45da56caa82bd86fc54da15574d8ec3d8fd61197733d581860738fc00b39a",
        "6434863e153531e4ac0ef10641483336572dfb5784c297b2e9b7ecfeaa5da19f",
        "70ab2ff06d9ff37079db8799684c7bdd8880d247e1cf9dfb511649149c06f8df",
    ),
    "v2": (
        "f33ff2695f0c71855039596f11eae18a5adfbc5ce3f9e449faf7a4cadc3ecfd5",
        "1680cb66cc1dd281789ef52560570b629e443e8ded9e33ccf3466c050a3e0c73",
        "b797c147a771a888c967bcdc74c423cf95e2017b872a735cf2de9147e50ad8b2",
        "4db3865555827bb9bc9438757bc4bb61e284bdceb1f4393413678ef32a15fa23",
        "ad0b7801f07d3947b49804ae5445561a108742418deba9f0c8976745fc80a16c",
    ),
}
LOOPBACK = {k: "127.0.0.1" for k in "ABCD"}
PORT = {"AB": 7337, "BC": 7341, "CD": 7342, "DA": 7343}
LIMIT = 65536
TIMEOUT = 15
INPUT = {"B": "mac", "C": "ring-bc", "D": "ring-cd"}
OUTPUT = {"B": "ring-bc", "C": "ring-cd", "D": "ring-da"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def addresses(data, local=False):
    require(isinstance(data, dict) and set(data) == set("ABCD"), "se esperan las cuatro IP A/B/C/D")
    for addr in data.values():
        require(isinstance(addr, str), "IP no válida")
        check_address(addr)
    if local:
        require(data == LOOPBACK, "el modo local exige loopback")
    else:
        require(len(set(data.values())) == 4 and not any(a.startswith("127.") for a in data.values()),
                "se necesitan cuatro direcciones privadas distintas")
    return data


def revision():
    # Compara el checkout de los equipos bajo control SSH y normaliza LF/CRLF.
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                   stdin=subprocess.DEVNULL, text=True).strip()
    digest = hashlib.sha256()
    for folder in (ROOT / "src/bcm", Path(__file__).resolve().parent):
        for path in sorted(folder.glob("*.py")):
            digest.update(path.name.encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n"))
    return head + "/" + digest.hexdigest()


def public(folder):
    if not folder.exists():
        create_identity(folder)
    cert = folder / "node.crt"
    require((folder / "node.key").is_file(), "identidad incompleta")
    return {"pem": cert.read_text(encoding="ascii"), "sha256": fingerprint(cert)}


def bind_peer(folder, cert):
    # Sin certificado desde SSH se necesita un emparejamiento manual previo.
    peer = folder / "peer.crt"
    if cert is None:
        require(peer.is_file(), f"falta emparejar {folder}")
    elif peer.exists():
        require(fingerprint(peer) == cert["sha256"], f"ha cambiado el par en {folder}")
    else:
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "public.crt"
            candidate.write_text(cert["pem"], encoding="ascii")
            pair(folder, candidate, cert["sha256"])


def emit(event, **data):
    print(json.dumps(dict(event=event, **data)), flush=True)


def control():
    data = loads_json(input())
    require(isinstance(data, dict), "se esperaba un mensaje del coordinador")
    return data


def saved(folder, digest):
    value = load_snapshot(folder / (digest + ".snapshot.json"))
    require(value.content_hash == digest, "el estado guardado no coincide con su referencia")
    return value


def receive(node, channel, hashes, i):
    report = work(node, channel, hashes[i], LIMIT)
    require(report["content_hash"] == hashes[i+1] and report["executed"] == 2,
            "resultado de quantum inesperado")
    emit("work", tls=channel.version(), reused=report["reused"], result=report["content_hash"])
    return saved(node.directory / "inbox", hashes[i+1])


def accept_once(node, server, expected_ip, operation):
    server.settimeout(60)
    raw, (ip, _) = server.accept()
    with raw:
        require(ip == expected_ip, "IP de origen inesperada")
        with node.secure(raw, TIMEOUT) as channel:
            return operation(channel)


def step(role, base, cfg, local=False, manual=False):
    hosts = addresses(cfg["hosts"], local)
    hashes = VECTORS[cfg["variant"]]
    i = "ABCD".index(role)
    incoming, outgoing = base / INPUT[role], base / OUTPUT[role]
    bind_peer(incoming, cfg.get("incoming"))
    bind_peer(outgoing, cfg.get("outgoing"))
    src = Node(incoming, server=True)
    dst = Node(outgoing, server=(role == "D"))
    inbox = incoming / "inbox"

    if role == "D":
        emit("ready")
        if local and cfg.get("stop"):
            emit("stopped")
            return
        request = control()
        require(request.get("action") == "fetch", "falta la orden de recepción")
        # D inicia TCP pero sigue siendo el trabajador y servidor TLS.
        with src.connect(hosts["C"], request["port"], TIMEOUT) as channel:
            final = receive(src, channel, hashes, 3)
        parent = saved(inbox, hashes[3])
        verify_parent(final, parent)

        def finish(channel):
            for value in (parent, final):
                transmit(channel, value, LIMIT, purpose="result")

        with dst.listen(hosts["D"], 0 if local else PORT["DA"]) as server:
            emit("return", port=server.getsockname()[1])
            accept_once(dst, server, hosts["A"], finish)
        emit("done", result=final.content_hash)
        return

    if role == "C" and cfg.get("resume"):
        value = saved(inbox, hashes[3])
        verify_parent(value, saved(inbox, hashes[2]))
        emit("ready")
        emit("saved", result=value.content_hash)
    else:
        edge = "AB" if role == "B" else "BC"
        with src.listen(hosts[role], 0 if local else PORT[edge]) as server:
            emit("ready", port=server.getsockname()[1])
            if manual:
                print("B preparado. Inicia la vuelta en A en los próximos 60 s.", flush=True)
            value = accept_once(src, server, hosts[edge[0]],
                                lambda channel: receive(src, channel, hashes, i))

    if role == "C":
        if cfg.get("stop"):
            require(local, "el corte simulado solo se admite en local")
            emit("stopped")
            return
        with dst.listen(hosts["C"], 0 if local else PORT["CD"]) as server:
            emit("waiting", port=server.getsockname()[1])
            report = accept_once(dst, server, hosts["D"],
                                 lambda channel: migrate(dst, channel, value, LIMIT))
    else:
        with dst.connect(hosts["C"], cfg["next_port"], TIMEOUT) as channel:
            report = migrate(dst, channel, value, LIMIT)
    require(report["content_hash"] == hashes[i+2], "acuse del siguiente nodo incorrecto")
    emit("done", result=report["content_hash"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("B", "C", "D"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local", type=Path)
    mode.add_argument("--manual", type=Path, help="fichero de direcciones para B sin SSH")
    parser.add_argument("--vuelta", action="store_true", help="usar v2 en B manual")
    args = parser.parse_args()
    role = args.role
    if args.manual:
        require(role == "B", "solo B admite inicio manual")
        cfg = {"hosts": load_json_file(args.manual), "variant": "v2" if args.vuelta else "v1",
               "next_port": PORT["BC"]}
        step(role, ROOT / ".bcm", cfg, manual=True)
        return

    base = args.local or ROOT / ".bcm"
    incoming, outgoing = base / INPUT[role], base / OUTPUT[role]
    emit("hello", role=role, revision=None if args.local else revision(),
         incoming=public(incoming), outgoing=public(outgoing))
    step(role, base, control(), local=bool(args.local))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        emit("error", message=f"{type(exc).__name__}: {exc}")
        sys.exit(1)
