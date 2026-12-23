"""Скан RTTI-имён MSVC в PE и группировка по пространствам имён.

Использование:
    python -X utf8 rtti_scan.py path/to/tanksblitz.exe [--filter SUBSTR] [--dump FILE]

RTTI-строка MSVC: .?AVClassName@Namespace@@ или .?AUStruct@Namespace@@.
Хранится в .rdata как C-строка в конце type descriptor; сканируем весь образ.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

# .?AV / .?AU / .?AW (enum) followed by chars up to @@
RTTI_RE = re.compile(rb"\.\?A[VUWT]([A-Za-z_$?@0-9`<>,\-\[\]:~*& ]{1,300}?)@@")


def demangle(raw: bytes) -> tuple[str, list[str]]:
    """Вернуть (полное имя через ::, список компонентов от класса к внешним)."""
    s = raw.decode("ascii", "replace")
    # MSVC RTTI name: Class@Namespace@Nested@@ -> components reversed
    parts = [p for p in s.split("@") if p != ""]
    parts.reverse()
    return "::".join(parts), parts


def scan(data: bytes) -> list[dict]:
    seen: dict[str, dict] = {}
    for m in RTTI_RE.finditer(data):
        try:
            full, parts = demangle(m.group(1))
        except Exception:
            continue
        if not full or full in seen:
            continue
        seen[full] = {
            "name": full,
            "parts": parts,
            "offset": m.start(),
            "raw": m.group(0).decode("ascii", "replace"),
        }
    return list(seen.values())


def top_namespace(parts: list[str]) -> str:
    # parts: [Class, ...namespaces from inner to outer] reversed -> [outer, ..., inner, Class]
    if len(parts) <= 1:
        return "(global)"
    return parts[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("exe")
    ap.add_argument("--filter", default=None, help="подстрока имени (case-insensitive)")
    ap.add_argument("--ns", default=None, help="пространство имён (top-level, точное)")
    ap.add_argument("--dump", default=None, help="сохранить JSON")
    ap.add_argument("--stats", action="store_true")
    args = ap.parse_args()

    data = Path(args.exe).read_bytes()
    classes = scan(data)
    print(f"RTTI-имён: {len(classes)}")

    if args.stats:
        c = collections.Counter(top_namespace(x["parts"]) for x in classes)
        for ns, n in c.most_common(40):
            print(f"{n:6d}  {ns}")

    sel = classes
    if args.ns is not None:
        sel = [x for x in sel if top_namespace(x["parts"]) == args.ns]
    if args.filter:
        f = args.filter.lower()
        sel = [x for x in sel if f in x["name"].lower()]
    for x in sorted(sel, key=lambda r: r["name"]):
        print(f"{x['name']}")

    if args.dump:
        Path(args.dump).write_text(json.dumps(classes, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
