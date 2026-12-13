"""Codificación JSON canónica y segura para documentos BCM."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Any

from .constants import MAX_INTEGER_BITS
from .errors import CanonicalizationError, DecodeError


def _normalize_text(value: str) -> str:
    # json.loads también admite sustitutos UTF-16 aislados en secuencias \u.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise CanonicalizationError("el JSON contiene Unicode inválido") from exc
    return unicodedata.normalize("NFC", value)


def normalize_json_value(value: object, path: str = "$", *, depth: int = 0) -> Any:
    """Devuelve una copia JSON inmutable por convención y normalizada a NFC.

    BCM/0.1-B excluye números de coma flotante, claves no textuales y cualquier
    objeto ejecutable de Python. Las tuplas se convierten en listas JSON.
    """

    if depth > 32:
        raise DecodeError("el JSON excede 32 niveles de anidación")
    if value is None or type(value) in {bool, int}:
        return value
    if isinstance(value, str):
        return _normalize_text(value)
    if isinstance(value, (list, tuple)):
        return [
            normalize_json_value(item, f"{path}[{index}]", depth=depth + 1)
            for index, item in enumerate(value)
        ]
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalizationError(f"{path} contiene una clave no textual")
            normalized_key = _normalize_text(key)
            if normalized_key in normalized:
                raise CanonicalizationError(
                    f"{path} contiene claves duplicadas tras normalizar Unicode"
                )
            normalized[normalized_key] = normalize_json_value(
                item, f"{path}.{normalized_key}", depth=depth + 1
            )
        return normalized

    raise CanonicalizationError(
        f"{path} contiene un tipo no canónico: {type(value).__name__}"
    )


def canonical_json_text(document: object) -> str:
    normalized = normalize_json_value(document)
    try:
        return json.dumps(
            normalized,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:  # defensa adicional de json.dumps
        raise CanonicalizationError("el documento no puede codificarse") from exc


def canonical_json_bytes(document: object) -> bytes:
    return canonical_json_text(document).encode("utf-8")


def _reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        normalized_key = _normalize_text(key)
        if normalized_key in result:
            raise DecodeError(f"clave JSON duplicada: {normalized_key!r}")
        result[normalized_key] = value
    return result


def _reject_non_finite_number(value: str) -> None:
    raise DecodeError(f"constante numérica JSON no admitida: {value}")


def _parse_json_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise DecodeError("el JSON contiene un entero fuera de límites") from exc
    if abs(parsed).bit_length() > MAX_INTEGER_BITS:
        raise DecodeError(
            f"un entero JSON excede el máximo de {MAX_INTEGER_BITS} bits"
        )
    return parsed


def loads_json(text: str) -> Any:
    try:
        document = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=_reject_non_finite_number,
            parse_int=_parse_json_integer,
        )
    except RecursionError as exc:
        raise DecodeError("demasiados niveles de anidación JSON") from exc
    except json.JSONDecodeError as exc:
        raise DecodeError(f"JSON inválido: {exc.msg}") from exc
    except ValueError as exc:
        raise DecodeError("el JSON contiene un número fuera de límites") from exc
    return normalize_json_value(document)


def load_json_file(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise DecodeError(f"{path} no contiene UTF-8 válido") from exc
    return loads_json(text)


def write_canonical_json_file(
    path: Path,
    document: object,
    *,
    overwrite: bool = False,
) -> None:
    mode = "w" if overwrite else "x"
    with path.open(mode, encoding="utf-8", newline="\n") as stream:
        stream.write(canonical_json_text(document))
        stream.write("\n")
