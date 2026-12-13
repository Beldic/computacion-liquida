"""Identidades de dos nodos de laboratorio con certificados autofirmados."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .errors import TransportError, WireProtocolError
from .transport import _validate_port, _validate_timeout, bind_listener, receive_exact

_PRIVATE = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
))
_SERVICE = "bcm.invalid"
PROTOCOL = "BCM-WIRE/0.4"

# La opción -addext no está disponible en todas las versiones de LibreSSL de macOS.
_CONFIG = f"""[req]
distinguished_name = dn
prompt = no
x509_extensions = extensions
[dn]
CN = BCM
[extensions]
subjectAltName = DNS:{_SERVICE}
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = clientAuth,serverAuth
"""


def check_address(host: str) -> None:
    try:
        addr = ipaddress.IPv4Address(host)
    except ValueError as exc:
        raise WireProtocolError("indica una IPv4 numérica de la LAN") from exc
    if not any(addr in net for net in _PRIVATE):
        raise WireProtocolError("solo se admiten IPv4 RFC 1918 y loopback")


def find_openssl() -> str | None:
    executable = shutil.which("openssl")
    if executable is None and os.name == "nt":
        git = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git"
        candidate = git / "mingw64/bin/openssl.exe"
        if candidate.is_file():
            return str(candidate)
    return executable


def create_identity(directory: Path) -> str:
    openssl = find_openssl()
    if not openssl:
        raise TransportError("para crear el nodo instala OpenSSL 3 o Git para Windows")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    key, cert = directory / "node.key", directory / "node.crt"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "node.cnf"
            config.write_text(_CONFIG, encoding="ascii")
            result = subprocess.run(
                [openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt",
                 "ec_paramgen_curve:prime256v1", "-nodes", "-days", "365", "-sha256",
                 "-config", str(config), "-subj", f"/CN=BCM-{uuid.uuid4().hex}",
                 "-keyout", str(key), "-out", str(cert)],
                capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
            )
        if result.returncode:
            raise TransportError("OpenSSL: " + result.stderr.decode(errors="replace").strip())
        if os.name != "nt":
            key.chmod(0o600)
        (directory / ".gitignore").write_text("*\n", encoding="ascii")
        return fingerprint(cert)
    except subprocess.TimeoutExpired as exc:
        raise TransportError("OpenSSL agotó el tiempo de generación") from exc
    finally:
        if not (cert.is_file() and key.is_file()):
            key.unlink(missing_ok=True)
            cert.unlink(missing_ok=True)
            directory.rmdir()


def _certificate(path: Path) -> bytes:
    try:
        return ssl.PEM_cert_to_DER_cert(path.read_text(encoding="ascii"))
    except ValueError as exc:
        raise TransportError(f"certificado PEM inválido en {path}") from exc


def fingerprint(path: Path) -> str:
    return hashlib.sha256(_certificate(path)).hexdigest()


def pair(directory: Path, public_cert: Path, expected: str) -> str:
    """Instala exclusivamente el certificado público cuya huella comprobó el usuario."""
    return _trust(directory, _certificate(public_cert), expected)


def _trust(directory: Path, data: bytes, expected: str) -> str:
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected.lower():
        raise TransportError("la huella no coincide con la publicada por el otro nodo")
    if digest == fingerprint(directory / "node.crt"):
        raise TransportError("se necesita el certificado del otro nodo")
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=data)
    with (directory / "peer.crt").open("x", encoding="ascii") as output:
        output.write(ssl.DER_cert_to_PEM_cert(data))
    return digest


def exchange(directory: Path, host: str, port: int, expected: str, *, listen: bool) -> str:
    """Intercambia solo certificados públicos. La confianza viene de la huella externa."""
    check_address(host)
    _validate_port(port)
    local = _certificate(directory / "node.crt")
    if listen:
        with bind_listener(host, port, backlog=1) as listener:
            listener.settimeout(120)
            raw, _ = listener.accept()
    else:
        raw = socket.create_connection((host, port), timeout=5)
    with raw:
        check_address(raw.getpeername()[0])
        raw.settimeout(5)
        raw.sendall(len(local).to_bytes(4, "big") + local)
        size = int.from_bytes(receive_exact(raw, 4), "big")
        if not 1 <= size <= 8192:
            raise WireProtocolError("tamaño de certificado incorrecto")
        return _trust(directory, receive_exact(raw, size), expected)


class Node:
    """Confía solo en el certificado intercambiado por un canal independiente."""

    def __init__(self, directory: Path, *, server: bool):
        self.directory = directory
        self.server = server
        cert = directory / "node.crt"
        self.local_id = fingerprint(cert)
        self.peer_cert = _certificate(directory / "peer.crt")
        self.peer_id = hashlib.sha256(self.peer_cert).hexdigest()
        if self.local_id == self.peer_id:
            raise TransportError("peer.crt debe identificar al otro nodo")
        protocol = ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT
        context = ssl.SSLContext(protocol)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.verify_mode = ssl.CERT_REQUIRED
        context.set_alpn_protocols([PROTOCOL])
        context.load_verify_locations(cadata=self.peer_cert)
        context.load_cert_chain(cert, directory / "node.key", password=b"")
        self.context = context

    def listen(self, host: str, port: int) -> socket.socket:
        check_address(host)
        return bind_listener(host, port, backlog=8)

    @contextmanager
    def connect(self, host: str, port: int, timeout: float) -> Iterator[ssl.SSLSocket]:
        check_address(host)
        _validate_port(port)
        _validate_timeout(timeout)
        try:
            raw = socket.create_connection((host, port), timeout=timeout)
        except OSError as exc:
            raise TransportError(f"no se pudo conectar con {host}:{port}: {exc}") from exc
        with raw, self.secure(raw, timeout) as channel:
            yield channel

    @contextmanager
    def secure(self, raw: socket.socket, timeout: float) -> Iterator[ssl.SSLSocket]:
        _validate_timeout(timeout)
        check_address(raw.getpeername()[0])
        raw.settimeout(timeout)
        try:
            connection = self.context.wrap_socket(
                raw, server_side=self.server,
                server_hostname=None if self.server else _SERVICE,
            )
        except OSError as exc:
            raise TransportError(f"no se pudo establecer TLS con el otro nodo: {exc}") from exc
        with connection:
            if connection.selected_alpn_protocol() != PROTOCOL:
                raise TransportError("el otro nodo no negoció BCM-WIRE/0.4")
            if connection.getpeercert(binary_form=True) != self.peer_cert:
                raise TransportError("el certificado recibido no coincide con peer.crt")
            yield connection
