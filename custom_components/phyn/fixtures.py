"""Summarize completed Phyn water events in the Home Assistant time zone."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .jnap import number


def _label(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("fixture_name") or value.get("name")
    return value.strip()[:80] if isinstance(value, str) and value.strip() else None


def classify(row: dict) -> tuple[str, str, float | None]:
    feedback = row.get("latest_user_feedback")
    result = row.get("latest_suggested_fixtures_result")
    options = result.get("suggested_fixtures") if isinstance(result, dict) else None
    candidates = (
        [f for f in options if isinstance(f, dict) and _label(f)] if isinstance(options, list) else []
    )
    if isinstance(feedback, dict):
        manual = _label(feedback) or _label(feedback.get("fixture"))
        if not manual and feedback.get("fixture_id") is not None:
            manual = next(
                (
                    _label(f)
                    for f in candidates
                    if str(f.get("fixture_id")) == str(feedback["fixture_id"])
                ),
                None,
            )
        if manual:
            return manual, "user", None
    best: tuple[str, str, float | None] = ("Unclassified", "unknown", None)
    for option in candidates:
        score = number(option.get("confidence_score"))
        if score is not None and (best[2] or 0) < score <= 1:
            best = (_label(option) or "Unclassified", "prediction", score)
    return best if best[2] is None else (best[0], best[1], round(best[2], 4))


def summarize(rows: list, now: datetime) -> dict[str, Any]:
    """Rebuild the window each time so corrections never double-count usage."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today = int(midnight.timestamp() * 1000)
    end = int(now.timestamp() * 1000)
    seen = set()
    events: list[tuple[int, dict[str, Any]]] = []
    totals: dict[str, float] = {}
    count = 0
    if not isinstance(rows, list):
        raise ValueError("Invalid water event response")
    for row in rows:
        if not isinstance(row, dict):
            continue
        start = row.get("open_edge_timestamp")
        stop = row.get("close_edge_timestamp")
        gallons = number(row.get("total_flow"))
        if (
            type(start) is not int
            or type(stop) is not int
            or not 0 < start <= stop <= end
            or gallons is None
            or gallons < 0
        ):
            continue
        event_id = str(row.get("id") or (start, stop))
        if event_id in seen:
            continue
        seen.add(event_id)
        label, source, score = classify(row)
        events.append(
            (
                stop,
                {
                    "fixture": label,
                    "source": source,
                    "confidence": score,
                    "gallons": round(gallons, 3),
                    "flow_gpm": number(row.get("flow_rate")),
                    "started": datetime.fromtimestamp(start / 1000, now.tzinfo).isoformat(),
                    "ended": datetime.fromtimestamp(stop / 1000, now.tzinfo).isoformat(),
                    "duration_s": round((stop - start) / 1000, 1),
                },
            )
        )
        if stop >= today:
            totals[label] = totals.get(label, 0) + gallons
            count += 1
    events.sort(key=lambda event: event[0], reverse=True)
    recent = [event for _, event in events[:10]]
    return {
        "latest": recent[0] if recent else {},
        "recent": recent,
        "day": now.date().isoformat(),
        "event_count": count,
        "gallons_by_fixture": {k: round(v, 3) for k, v in sorted(totals.items())},
        "gallons": round(sum(totals.values()), 3),
    }
