"""Battle-level validation.

Validation verifies provenance and internal consistency, not gameplay results.
A battle can be complete even when the telemetry it contains is sparse.
"""

from __future__ import annotations

from typing import Any, Iterable

from .models import BattleSession, Phase

PHASE_ORDER = {
    Phase.IDLE: 0,
    Phase.CREATED: 1,
    Phase.LOADING: 2,
    Phase.LOADED: 3,
    # The client emits LEAVE and WAIT in either order at battle end.
    Phase.LEAVING: 4,
    Phase.ENDING: 4,
    Phase.UNLOADING: 5,
    Phase.UNLOADED: 6,
}


def check(
    checks: list[dict[str, Any]],
    check_id: str,
    ok: bool,
    detail: str,
    *,
    severity: str = "critical",
) -> None:
    checks.append(
        {
            "id": check_id,
            "ok": bool(ok),
            "severity": severity,
            "detail": detail,
        }
    )


def validate_battle(
    session: BattleSession,
    events_meta: list[dict[str, Any]],
    *,
    raw_line_count: int,
    event_types: Iterable[str],
    latencies: list[float],
    snapshot_count: int,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    types = set(event_types)
    no_live_events = not any(item.get("delivery") == "live_tail" for item in events_meta)

    check(checks, "battle_created", "battle_created" in types, "battle_created event present")
    check(
        checks,
        "self_vehicle_identity",
        "self_vehicle_id" in types and session.self_vehicle_id is not None,
        f"self vehicle entity id: {session.self_vehicle_id}",
    )
    check(
        checks,
        "source_lines",
        raw_line_count > 0 and session.first_line_no is not None and session.last_line_no is not None,
        f"raw lines={raw_line_count}, line range="
        f"{session.first_line_no}..{session.last_line_no}",
    )

    complete = session.status == "complete"
    check(
        checks,
        "unload_observed",
        "battle_state" in types and session.unloaded_at is not None,
        f"status={session.status}, reason={session.closed_reason}, "
        f"unloaded_at={session.unloaded_at.isoformat() if session.unloaded_at else None}",
        severity="critical" if complete else "warning",
    )

    phases: list[Phase] = [Phase(item["phase"]) for item in events_meta if item.get("phase")]
    order_violations = 0
    last = 0
    for phase in phases:
        index = PHASE_ORDER.get(phase)
        if index is None:
            continue
        if index < last:
            order_violations += 1
        last = max(last, index)
    check(
        checks,
        "phase_order",
        order_violations == 0,
        f"out-of-order phase observations: {order_violations}",
        severity="warning",
    )

    times = [item["occurred_at"] for item in events_meta if item.get("occurred_at")]
    inversions = 0
    for previous, current in zip(times, times[1:]):
        if current < previous:
            inversions += 1
    check(
        checks,
        "event_time_order",
        inversions == 0,
        f"timestamp inversions: {inversions}",
        severity="warning",
    )

    ids = [item["event_id"] for item in events_meta if item.get("event_id")]
    check(
        checks,
        "unique_event_ids",
        len(ids) == len(set(ids)),
        f"events={len(ids)}, unique={len(set(ids))}",
    )

    module_payloads = [
        item for item in events_meta if item.get("event_type") in {"module_damaged", "module_destroyed"}
    ]
    attribution_ok = all(
        item.get("payload", {}).get("attribution") == "unknown" for item in module_payloads
    )
    check(
        checks,
        "module_attribution_not_invented",
        attribution_ok,
        f"module events={len(module_payloads)}; all carry attribution=unknown",
    )

    check(
        checks,
        "snapshots_present",
        snapshot_count > 0,
        f"snapshots={snapshot_count}"
        + (" (offline scan does not sample)" if no_live_events else ""),
        severity="info" if no_live_events else "warning",
    )

    negative = [value for value in latencies if value < 0]
    check(
        checks,
        "latency_nonnegative",
        not negative,
        f"live latency samples={len(latencies)}, negative={len(negative)}",
        severity="warning",
    )

    failed_critical = [item for item in checks if not item["ok"] and item["severity"] == "critical"]
    failed_warning = [item for item in checks if not item["ok"] and item["severity"] == "warning"]
    status = "fail" if failed_critical else "warn" if failed_warning else "pass"
    return {
        "status": status,
        "checks": checks,
        "failed": [
            item["id"] for item in checks if not item["ok"] and item["severity"] != "info"
        ],
        "informational": [
            item["id"] for item in checks if not item["ok"] and item["severity"] == "info"
        ],
        "note": "validation covers source consistency and provenance only",
    }


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * weight


def latency_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 1),
        "median_ms": round(percentile(ordered, 0.5) or 0.0, 1),
        "p95_ms": round(percentile(ordered, 0.95) or 0.0, 1),
        "max_ms": round(ordered[-1], 1),
        "mean_ms": round(sum(ordered) / len(ordered), 1),
    }
