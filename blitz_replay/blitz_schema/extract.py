"""Команда extract: exe -> schemas/<версия>/."""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

from . import __version__, store
from .pe_image import Image


def run(exe: Path, root: Path, version: str | None, force: bool, say=print) -> Path:
    say(f"Читаю {exe} ({exe.stat().st_size / 1e6:.1f} МБ)")
    image = Image(exe)
    version = version or image.detect_version()
    if not version:
        raise SystemExit(
            "Не удалось определить версию клиента автоматически. "
            "Укажите её: --version 26.12.1_ruby (так же, как в заголовке реплея)."
        )
    out = root / version
    if (out / "manifest.json").exists() and not force:
        raise SystemExit(f"{out} уже существует. Добавьте --force, чтобы перезаписать.")
    say(f"Версия клиента: {version}")

    from .layout import extract_layout
    from .protos import extract_descriptors, to_json, to_proto_text

    say("1/2 Протобуф-схемы (арена-события, результаты боя, ...)")
    descriptors = extract_descriptors(image)
    protos = to_json(descriptors)
    if not protos:
        raise SystemExit("В файле не найдено ни одной схемы: это точно tanksblitz.exe?")
    proto_dir = out / "proto"
    proto_dir.mkdir(parents=True, exist_ok=True)
    for old in proto_dir.glob("*.proto"):
        old.unlink()
    for name, fd in descriptors.items():
        if name.startswith("google/"):
            continue
        (proto_dir / name.replace("/", "__")).write_text(to_proto_text(fd), encoding="utf-8")
    say(f"    схем: {len(protos)}")

    say("2/2 Методы и свойства сущностей (эмуляция, около 10–20 секунд)")
    layout = extract_layout(image, progress=lambda c, k, n: say(f"    {c}.{k}: {n}"))

    store.save_json(out, "protos.json", protos)
    store.save_json(out, "layout.json", layout)
    store.save_json(out, "manifest.json", {
        "client_version": version,
        "exe_name": exe.name,
        "exe_size": exe.stat().st_size,
        "exe_sha256": hashlib.sha256(image.data).hexdigest(),
        "extracted": date.today().isoformat(),
        "tool_version": __version__,
        "proto_files": len(protos),
        "entity_classes": sorted(layout),
    })
    say(f"Готово: {out}")
    return out
