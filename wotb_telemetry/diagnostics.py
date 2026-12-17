"""Source-discovery diagnostics: template inventory and tail statistics."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .models import ParsedLine
from .util import iso_utc, utc_now

TAG_FILTER = {"battle", "replay", "legacy", "net", "prebattle"}
MAX_PER_TAG = 4000
MAX_TOTAL = 16000

HEX_RE = re.compile(r"\b[0-9A-Fa-f]{6,}\b")
IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
PATH_RE = re.compile(r"[A-Za-z]:[/\\][^\s\"']+")
NUMBER_RE = re.compile(r"\d+")


def normalize_template(message: str) -> str:
    text = PATH_RE.sub("<path>", message)
    text = IP_RE.sub("<ip>", text)
    text = HEX_RE.sub("<hex>", text)
    text = NUMBER_RE.sub("<n>", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:300]


class TemplateCatalog:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.dropped = Counter()
        self.lines_seen = 0
        self.by_tag = Counter()

    def observe(self, line: ParsedLine) -> None:
        if line.message is None or line.tag not in TAG_FILTER:
            return
        self.lines_seen += 1
        self.by_tag[line.tag] += 1
        template = normalize_template(line.message)
        key = (line.tag or "", line.level or "", template)
        entry = self.entries.get(key)
        if entry is None:
            tag_count = sum(1 for item in self.entries if item[0] == line.tag)
            if len(self.entries) >= MAX_TOTAL or tag_count >= MAX_PER_TAG:
                self.dropped[line.tag or "?"] += 1
                return
            entry = {
                "tag": line.tag,
                "level": line.level,
                "template": template,
                "count": 0,
                "first_seen": iso_utc(line.occurred_at or line.delivered_at),
                "last_seen": iso_utc(line.occurred_at or line.delivered_at),
                "first_line_no": line.source.line_no,
                "last_line_no": line.source.line_no,
                "example": line.raw,
            }
            self.entries[key] = entry
        entry["count"] += 1
        entry["last_seen"] = iso_utc(line.occurred_at or line.delivered_at)
        entry["last_line_no"] = line.source.line_no

    def to_dict(self) -> dict[str, Any]:
        rows = sorted(
            self.entries.values(),
            key=lambda item: (item["tag"], -item["count"], item["template"]),
        )
        return {
            "schema_version": 1,
            "generated_at": iso_utc(utc_now()),
            "tags": sorted(TAG_FILTER),
            "lines_seen": self.lines_seen,
            "lines_by_tag": dict(self.by_tag),
            "unique_templates": len(rows),
            "templates": rows,
            "dropped": dict(self.dropped),
            "note": "numbers, hex ids, IPs and paths are normalized to placeholders",
        }


class TailStats:
    def __init__(self) -> None:
        self.polls = 0
        self.batches = 0
        self.lines = 0
        self.empty_polls = 0
        self.max_batch = 0
        self.switches = 0
        self.errors = 0

    def observe_batch(self, count: int) -> None:
        self.polls += 1
        if count:
            self.batches += 1
            self.lines += count
            self.max_batch = max(self.max_batch, count)
        else:
            self.empty_polls += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "polls": self.polls,
            "non_empty_batches": self.batches,
            "lines": self.lines,
            "empty_polls": self.empty_polls,
            "max_batch_lines": self.max_batch,
            "log_switches": self.switches,
            "errors": self.errors,
            "mean_batch_lines": round(self.lines / self.batches, 2) if self.batches else 0,
        }
