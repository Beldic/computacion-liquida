"""Recepción acotada para uno o varios clientes independientes."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from .errors import TransportError
from .transport import _validate_timeout


def serve(
    listener: socket.socket, handle: Callable[[socket.socket], None],
    *, timeout: float, continuous: bool, stop: threading.Event | None = None,
) -> None:
    """Limita tanto la concurrencia como la cola. Permite Ctrl+C en Windows."""
    _validate_timeout(timeout)
    stop = stop or threading.Event()
    available = threading.BoundedSemaphore(4)

    def dispatch(raw: socket.socket) -> None:
        try:
            with raw:
                handle(raw)
        finally:
            available.release()

    deadline = time.monotonic() + timeout
    with ThreadPoolExecutor(max_workers=4) as pool:
        while not stop.is_set():
            if not continuous and time.monotonic() >= deadline:
                raise TransportError("tiempo agotado esperando una conexión")
            if not available.acquire(timeout=0.25):
                continue
            remaining = deadline - time.monotonic()
            listener.settimeout(0.25 if continuous else max(0.001, min(0.25, remaining)))
            try:
                raw, _ = listener.accept()
            except TimeoutError:
                available.release()
                continue
            if continuous:
                pool.submit(dispatch, raw)
            else:
                dispatch(raw)
                return
