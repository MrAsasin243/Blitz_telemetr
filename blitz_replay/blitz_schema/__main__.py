"""python -m blitz_schema <команда>"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import store
from .contract import check_fields, check_layout
from .diffing import diff_layout, diff_protos


def _cmd_extract(args) -> int:
    from . import extract

    try:
        extract.run(Path(args.exe), Path(args.schemas), args.version, args.force)
    except ImportError as exc:
        print(
            f"Не хватает библиотеки: {exc.name}. Установите: "
            "pip install -r blitz_schema/requirements.txt",
            file=sys.stderr,
        )
        return 2
    print("\nДалее: python -m blitz_schema check <версия>")
    return 0


def _cmd_check(args) -> int:
    folder = store.resolve(args.version, Path(args.schemas))
    manifest = store.load_json(folder, "manifest.json")
    version = manifest["client_version"]
    results = check_fields(store.load_json(folder, "protos.json")) + check_layout(
        store.load_json(folder, "layout.json")
    )
    failed = [r for r in results if not r.ok]
    print(f"Версия клиента {version}: проверено {len(results)} предположений декодера\n")
    for r in failed:
        print(f"  НАРУШЕНО  {r.rule}\n            {r.detail}\n            чинить в: {r.used_by}")
    if not failed:
        print("  Все предположения выполнены.")
    print(f"\nИтого: {len(results) - len(failed)} из {len(results)} в порядке")
    if failed:
        print("Декодер для этой версии работать может, но данные нельзя считать надёжными, "
              "пока нарушения не разобраны.")
        return 1
    if args.approve:
        from blitz_replay import versions

        versions.approve(version, f"blitz_schema check, exe sha256 {manifest['exe_sha256'][:12]}")
        print(f"Версия {version} добавлена в blitz_replay/verified_versions.json")
    else:
        print("Если реплеи этой версии тоже разбираются без ошибок, добавьте --approve.")
    return 0


def _cmd_diff(args) -> int:
    root = Path(args.schemas)
    a, b = store.resolve(args.old, root), store.resolve(args.new, root)
    va = store.load_json(a, "manifest.json")["client_version"]
    vb = store.load_json(b, "manifest.json")["client_version"]
    print(f"Сравнение {va} -> {vb}\n")
    pl, pr = diff_protos(store.load_json(a, "protos.json"), store.load_json(b, "protos.json"))
    ll, lr = diff_layout(store.load_json(a, "layout.json"), store.load_json(b, "layout.json"))
    print("== Protobuf-схемы ==")
    print("\n".join(pl) if pl else "без изменений")
    print("\n== Методы и свойства сущностей ==")
    print("\n".join(ll) if ll else "без изменений")
    risky = pr + lr
    print(f"\nИзменений, затрагивающих декодер: {risky}")
    return 1 if risky else 0


def _cmd_versions(args) -> int:
    from blitz_replay import versions

    verified = versions.load()
    found = store.list_versions(Path(args.schemas))
    print("Схемы в папке:", ", ".join(found) or "нет")
    print("Проверены для декодера:", ", ".join(sorted(verified)) or "нет")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="blitz_schema", description=__doc__)
    parser.add_argument("--schemas", default=str(store.DEFAULT_ROOT),
                        help="папка со схемами (по умолчанию ./schemas)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("extract", help="извлечь схему из tanksblitz.exe")
    p.add_argument("exe")
    p.add_argument("--version", help="версия клиента, если не определилась сама")
    p.add_argument("--force", action="store_true", help="перезаписать существующую схему")
    p.set_defaults(func=_cmd_extract)

    p = sub.add_parser("check", help="проверить, что декодер подходит этой версии")
    p.add_argument("version", help="версия клиента или путь к папке схемы")
    p.add_argument("--approve", action="store_true",
                   help="при успехе пометить версию как проверенную")
    p.set_defaults(func=_cmd_check)

    p = sub.add_parser("diff", help="что изменилось между двумя версиями")
    p.add_argument("old")
    p.add_argument("new")
    p.set_defaults(func=_cmd_diff)

    p = sub.add_parser("versions", help="список известных версий")
    p.set_defaults(func=_cmd_versions)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
