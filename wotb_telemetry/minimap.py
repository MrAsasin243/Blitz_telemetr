"""Exact map/mode resolution and safe local minimap serving.

The registry deliberately resolves map *resources*, not display-name prefixes:
variants sharing the same .sc2 resource share one minimap HTML file.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

MODES = frozenset({"encounter", "supremacy"})
_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+_minimap_(?:encounter|supremacy)\.html$", re.I)


class MapRegistryError(RuntimeError):
    """Raised when map_registry.json is malformed."""


def _norm(value: Any) -> str:
    if value is None:
        return ""
    return unicodedata.normalize("NFKC", str(value).replace("\\", "/")).strip().casefold()


def _resource_stem(local_name: str) -> str:
    normalized = str(local_name).replace("\\", "/").strip("/")
    path = PurePosixPath(normalized)
    if path.suffix.casefold() != ".sc2" or len(path.parts) < 1:
        raise MapRegistryError(f"Некорректный localName ресурса карты: {local_name!r}")
    return path.stem


def load_map_registry(path: Path | str) -> list[dict[str, Any]]:
    """Load and validate the registry. Missing or malformed files are errors."""
    source = Path(path)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise MapRegistryError(f"Не удалось прочитать справочник карт: {source}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise MapRegistryError(f"Некорректный JSON справочника карт: {source}: {exc}") from exc
    if not isinstance(raw, list):
        raise MapRegistryError("Справочник карт должен содержать JSON-массив записей.")

    rows: list[dict[str, Any]] = []
    ids: set[int] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise MapRegistryError(f"Запись карты #{index + 1} должна быть объектом.")
        required = ("id", "name", "localName", "name_ru")
        missing = [key for key in required if key not in item]
        if missing:
            raise MapRegistryError(
                f"В записи карты #{index + 1} отсутствуют поля: {', '.join(missing)}."
            )
        try:
            map_id = int(item["id"])
        except (TypeError, ValueError) as exc:
            raise MapRegistryError(f"Некорректный ID карты в записи #{index + 1}.") from exc
        if map_id in ids:
            raise MapRegistryError(f"Повторяющийся ID карты: {map_id}.")
        ids.add(map_id)
        name = str(item["name"]).strip()
        local_name = str(item["localName"]).replace("\\", "/").strip()
        name_ru = str(item["name_ru"]).strip()
        if not name or not name_ru:
            raise MapRegistryError(f"Пустое название карты в записи #{index + 1}.")
        stem = _resource_stem(local_name)
        rows.append({
            "id": map_id,
            "name": name,
            "localName": local_name,
            "name_ru": name_ru,
            "resource_stem": stem,
        })
    return rows


def safe_minimap_file(minimap_dir: Path | str, filename: str) -> Path:
    """Resolve a single HTML filename directly inside minimap_dir.

    Rejects URL/path traversal, nested paths and symlinks escaping the folder.
    """
    if not isinstance(filename, str) or not _FILENAME_RE.fullmatch(filename):
        raise ValueError("Недопустимое имя файла миникарты.")
    if filename in {".", ".."} or "/" in filename or "\\" in filename:
        raise ValueError("Недопустимый путь к миникарте.")
    root = Path(minimap_dir).resolve(strict=True)
    candidate = (root / filename).resolve(strict=True)
    if candidate.parent != root or not candidate.is_file():
        raise ValueError("Файл миникарты находится за пределами разрешённой директории.")
    return candidate


class MapRegistry:
    """Resolve map aliases and battle mode to an existing HTML minimap."""

    def __init__(self, registry_path: Path | str, minimap_dir: Path | str):
        self.registry_path = Path(registry_path)
        self.minimap_dir = Path(minimap_dir)
        self._rows: list[dict[str, Any]] | None = None
        self._load_error: str | None = None

    def _ensure_loaded(self) -> list[dict[str, Any]]:
        if self._rows is None and self._load_error is None:
            try:
                self._rows = load_map_registry(self.registry_path)
            except MapRegistryError as exc:
                self._load_error = str(exc)
        if self._load_error is not None:
            raise MapRegistryError(self._load_error)
        assert self._rows is not None
        return self._rows

    def _find_map(self, value: Any, map_id: Any = None) -> dict[str, Any] | None:
        rows = self._ensure_loaded()
        if map_id not in (None, ""):
            try:
                wanted_id = int(map_id)
            except (TypeError, ValueError):
                return None
            return next((row for row in rows if row["id"] == wanted_id), None)

        key = _norm(value)
        if not key:
            return None
        # A numeric value is an ID only when that ID actually exists. If not,
        # exact name matching is still allowed (there is no substring fallback).
        if key.isdecimal():
            numeric = int(key)
            by_id = next((row for row in rows if row["id"] == numeric), None)
            if by_id is not None:
                return by_id

        matches: list[dict[str, Any]] = []
        for row in rows:
            local = row["localName"].replace("\\", "/")
            basename = PurePosixPath(local).name
            aliases = {
                _norm(row["name"]),
                _norm(local),
                _norm(basename),
                _norm(PurePosixPath(local).stem),
                _norm(str(PurePosixPath(local).with_suffix(""))),
                _norm(row["name_ru"]),
            }
            if key in aliases:
                matches.append(row)
        if not matches:
            return None
        stems = {row["resource_stem"] for row in matches}
        if len(stems) != 1:
            raise MapRegistryError(
                f"Значение карты {value!r} неоднозначно: совпадают разные ресурсы .sc2."
            )
        # Prefer an exact internal Name; this ensures the returned descriptor
        # reflects the observed map variant when aliases share geometry.
        return next((row for row in matches if _norm(row["name"]) == key), matches[0])

    def resolve(self, map_value: Any, mode_value: Any, map_id: Any = None) -> dict[str, Any]:
        """Return a structured result suitable for /api/minimap."""
        try:
            entry = self._find_map(map_value, map_id)
        except MapRegistryError as exc:
            return {
                "available": False,
                "filename": None,
                "map_name": None,
                "map_name_ru": None,
                "mode": None,
                "error": "registry_error",
                "reason": str(exc),
            }
        if entry is None:
            return {
                "available": False,
                "filename": None,
                "map_name": None,
                "map_name_ru": None,
                "mode": None,
                "error": "unknown_map",
                "reason": f"Карта не найдена в справочнике: {map_value if map_value not in (None, '') else map_id!r}.",
            }

        mode = _norm(mode_value)
        if mode not in MODES:
            return {
                "available": False,
                "filename": None,
                "map_name": entry["name"],
                "map_name_ru": entry["name_ru"],
                "mode": None,
                "error": "unknown_mode",
                "reason": (
                    f"Неизвестный режим боя: {mode_value!r}. "
                    "Поддерживаются только encounter и supremacy; алиасы автоматически не предполагаются."
                ),
            }

        filename = f"{entry['resource_stem']}_minimap_{mode}.html"
        try:
            file_path = safe_minimap_file(self.minimap_dir, filename)
        except FileNotFoundError:
            return {
                "available": False,
                "filename": filename,
                "map_name": entry["name"],
                "map_name_ru": entry["name_ru"],
                "mode": mode,
                "error": "minimap_missing",
                "reason": f"HTML-миникарта пока не создана: {filename}.",
            }
        except (ValueError, OSError) as exc:
            return {
                "available": False,
                "filename": filename,
                "map_name": entry["name"],
                "map_name_ru": entry["name_ru"],
                "mode": mode,
                "error": "minimap_unavailable",
                "reason": f"Не удалось безопасно открыть миникарту: {exc}",
            }
        return {
            "available": True,
            "filename": filename,
            "map_name": entry["name"],
            "map_name_ru": entry["name_ru"],
            "map_id": entry["id"],
            "map_resource": entry["localName"],
            "mode": mode,
            "url": "/minimaps/" + quote(filename),
            "error": None,
            "reason": None,
            "size": file_path.stat().st_size,
        }


def inject_minimap_bridge(html: bytes) -> bytes:
    """Inject dashboard-only CSS and bridge into a served copy of an HTML map."""
    try:
        source = html.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("HTML миникарты не является корректным UTF-8.") from exc
    injection = """
<style id="wotb-dashboard-embed">
  #toolbar { top: 6px !important; left: 6px !important; right: 6px !important;
    max-width: calc(100vw - 12px) !important; padding: 5px 7px !important;
    gap: 5px !important; font-size: 11px !important; }
  #toolbar strong { font-size: 11px !important; margin-right: 4px !important; }
  #toolbar button { padding: 4px 6px !important; font-size: 10px !important; }
  #toolbar #fullscreen { display: none !important; }
  #hint { display: none !important; }
  #status { right: 6px !important; bottom: 6px !important; font-size: 10px !important; }
</style>
<script src="/minimap-bridge.js" defer></script>
"""
    marker = "</body>"
    index = source.lower().rfind(marker)
    if index < 0:
        raise ValueError("В HTML миникарты отсутствует закрывающий тег body.")
    # The Base64 image and original script remain byte-for-byte unchanged.
    return (source[:index] + injection + source[index:]).encode("utf-8")
