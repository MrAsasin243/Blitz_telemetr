"""Достаёт из exe вшитые protobuf-схемы (FileDescriptorProto)."""

from __future__ import annotations

import re
from typing import Any

from .pe_image import Image

_NAME = re.compile(rb"\x0a([\x05-\x7f])([A-Za-z0-9_/\.]{3,120}\.proto)")


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, pos


def _descriptor_end(data: bytes, start: int) -> int:
    """Конец сообщения FileDescriptorProto: идём, пока номера полей 1..12."""
    pos = start
    while pos < len(data):
        try:
            tag, nxt = _varint(data, pos)
            number, wire = tag >> 3, tag & 7
            if not 1 <= number <= 12 or wire not in (0, 2):
                break
            if wire == 0:
                _, nxt = _varint(data, nxt)
            else:
                length, nxt = _varint(data, nxt)
                if nxt + length > len(data):
                    break
                nxt += length
        except IndexError:
            break
        pos = nxt
    return pos


def extract_descriptors(image: Image) -> dict[str, Any]:
    from google.protobuf import descriptor_pb2

    found: dict[str, Any] = {}
    for m in _NAME.finditer(image.data):
        if len(m.group(2)) != m.group(1)[0]:
            continue
        blob = image.data[m.start():_descriptor_end(image.data, m.start())]
        fd = descriptor_pb2.FileDescriptorProto()
        try:
            fd.ParseFromString(blob)
        except Exception:  # noqa: BLE001 - случайное совпадение, не схема
            continue
        if fd.name == m.group(2).decode() and (fd.message_type or fd.enum_type):
            found[fd.name] = fd
    return found


def _flatten(prefix: str, message, out: dict) -> None:
    from google.protobuf import descriptor_pb2 as D

    names = {v: k[5:].lower() for k, v in D.FieldDescriptorProto.Type.items()}
    oneofs = [o.name for o in message.oneof_decl]
    fields = {}
    for f in message.field:
        fields[str(f.number)] = {
            "name": f.name,
            "type": f.type_name.lstrip(".") if f.type_name else names[f.type],
            "repeated": f.label == D.FieldDescriptorProto.LABEL_REPEATED,
            "oneof": oneofs[f.oneof_index] if f.HasField("oneof_index") and not f.proto3_optional else None,
        }
    full = f"{prefix}{message.name}"
    out[full] = fields
    for nested in message.nested_type:
        if not nested.options.map_entry:
            _flatten(full + ".", nested, out)


def to_json(descriptors: dict[str, Any]) -> dict:
    """Плоский словарь: файл -> {package, messages: {Имя: {номер: поле}}, enums}."""
    result = {}
    for name, fd in sorted(descriptors.items()):
        if name.startswith("google/"):
            continue
        messages: dict = {}
        for m in fd.message_type:
            _flatten("", m, messages)
        result[name] = {
            "package": fd.package,
            "messages": messages,
            "enums": {e.name: {v.name: v.number for v in e.value} for e in fd.enum_type},
        }
    return result


def to_proto_text(fd) -> str:
    """Читаемая запись схемы в синтаксисе .proto (для людей, не для protoc)."""
    from google.protobuf import descriptor_pb2 as D

    types = {v: k[5:].lower() for k, v in D.FieldDescriptorProto.Type.items()}

    def tname(f):
        return f.type_name.lstrip(".") if f.type_name else types[f.type]

    def enum(e, ind):
        pad = "  " * ind
        return [f"{pad}enum {e.name} {{"] + [f"{pad}  {v.name} = {v.number};" for v in e.value] + [f"{pad}}}"]

    def message(m, ind):
        pad = "  " * ind
        out = [f"{pad}message {m.name} {{"]
        maps = {n.name: n for n in m.nested_type if n.options.map_entry}
        oneofs = [o.name for o in m.oneof_decl]
        current = None
        for f in m.field:
            entry = maps.get(f.type_name.rsplit(".", 1)[-1]) if f.type_name else None
            if entry is not None:
                out.append(f"{pad}  map<{tname(entry.field[0])}, {tname(entry.field[1])}> {f.name} = {f.number};")
                continue
            if f.HasField("oneof_index") and not f.proto3_optional and oneofs[f.oneof_index] != current:
                current = oneofs[f.oneof_index]
                out.append(f"{pad}  // oneof {current}")
            label = "repeated " if f.label == D.FieldDescriptorProto.LABEL_REPEATED else ""
            out.append(f"{pad}  {label}{tname(f)} {f.name} = {f.number};")
        for n in m.nested_type:
            if not n.options.map_entry:
                out += message(n, ind + 1)
        for e in m.enum_type:
            out += enum(e, ind + 1)
        out.append(f"{pad}}}")
        return out

    lines = [f"// {fd.name}  package={fd.package}", f'syntax = "{fd.syntax or "proto2"}";']
    lines += [f'import "{d}";' for d in fd.dependency]
    for e in fd.enum_type:
        lines += enum(e, 0)
    for m in fd.message_type:
        lines += message(m, 0)
    return "\n".join(lines) + "\n"
