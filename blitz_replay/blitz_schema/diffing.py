"""Сравнение схем двух версий клиента."""

from __future__ import annotations

from .contract import CONTRACT_KEYS


def _mark(key: tuple) -> str:
    return "  ⚠ ИСПОЛЬЗУЕТСЯ ДЕКОДЕРОМ" if key in CONTRACT_KEYS else ""


def _size(value: int) -> str:
    return "переменная" if value < 0 else f"{value} байт"


def diff_protos(old: dict, new: dict) -> tuple[list[str], int]:
    lines: list[str] = []
    risky = 0
    for file in sorted(set(old) | set(new)):
        if file not in new:
            lines.append(f"- файл {file} удалён")
            continue
        if file not in old:
            lines.append(f"+ файл {file} добавлен")
            continue
        a, b = old[file]["messages"], new[file]["messages"]
        for name in sorted(set(a) | set(b)):
            if name not in b:
                lines.append(f"- {file}: сообщение {name} удалено")
            elif name not in a:
                lines.append(f"+ {file}: сообщение {name} добавлено")
            else:
                for number in sorted(set(a[name]) | set(b[name]), key=int):
                    fa, fb = a[name].get(number), b[name].get(number)
                    key = ("proto", file, name, int(number))
                    if fa == fb:
                        continue
                    if fb is None:
                        text = f"- {file}: {name}.{fa['name']} = {number} удалено"
                    elif fa is None:
                        text = f"+ {file}: {name}.{fb['name']} = {number} добавлено"
                    else:
                        text = (f"~ {file}: {name} №{number}: "
                                f"{fa['name']}:{fa['type']} -> {fb['name']}:{fb['type']}")
                    mark = _mark(key)
                    risky += bool(mark)
                    lines.append(text + mark)
        for enum in sorted(set(old[file]["enums"]) | set(new[file]["enums"])):
            if old[file]["enums"].get(enum) != new[file]["enums"].get(enum):
                lines.append(f"~ {file}: enum {enum} изменён")
    return lines, risky


def diff_layout(old: dict, new: dict) -> tuple[list[str], int]:
    lines: list[str] = []
    risky = 0
    for cls in sorted(set(old) | set(new)):
        if cls not in new:
            lines.append(f"- класс {cls} удалён")
            continue
        if cls not in old:
            lines.append(f"+ класс {cls} добавлен")
            continue
        for kind in ("methods", "properties"):
            a, b = old[cls].get(kind) or {}, new[cls].get(kind) or {}
            for ident in sorted(set(a) | set(b), key=int):
                key = ("layout", cls, kind, int(ident))
                if a.get(ident) == b.get(ident):
                    continue
                if ident not in b:
                    text = f"- {cls}.{kind}[{ident}] удалён (был {_size(a[ident])})"
                elif ident not in a:
                    text = f"+ {cls}.{kind}[{ident}] добавлен ({_size(b[ident])})"
                else:
                    text = f"~ {cls}.{kind}[{ident}]: {_size(a[ident])} -> {_size(b[ident])}"
                mark = _mark(key)
                risky += bool(mark)
                lines.append(text + mark)
    return lines, risky
