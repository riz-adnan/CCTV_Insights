from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any


BILLING_WINDOW = timedelta(minutes=5)
STALE_FEED_WINDOW = timedelta(minutes=10)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def non_staff_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event for event in events if not event.get("is_staff", False)]


def event_visitor_ids(events: list[dict[str, Any]], event_types: set[str] | None = None) -> set[str]:
    return {
        event["visitor_id"]
        for event in events
        if event.get("visitor_id") and (event_types is None or event.get("event_type") in event_types)
    }


def converted_visitors(events: list[dict[str, Any]], transactions: list[dict[str, Any]]) -> set[str]:
    billing_events = [
        event
        for event in events
        if event.get("event_type") == "BILLING_QUEUE_JOIN" and event.get("timestamp") is not None
    ]
    converted: set[str] = set()

    for transaction in transactions:
        transaction_time = transaction.get("timestamp")

        if transaction_time is None:
            continue

        transaction_time = as_utc(transaction_time)

        for event in billing_events:
            event_time = as_utc(event["timestamp"])

            if transaction_time - BILLING_WINDOW <= event_time <= transaction_time:
                converted.add(event["visitor_id"])
                break

    return converted


def average_dwell_per_zone(events: list[dict[str, Any]]) -> dict[str, float]:
    dwell_by_zone: dict[str, list[int]] = defaultdict(list)

    for event in events:
        if event.get("event_type") != "ZONE_DWELL":
            continue

        zone_id = event.get("zone_id")
        dwell_ms = event.get("dwell_ms")

        if zone_id and dwell_ms is not None:
            dwell_by_zone[zone_id].append(int(dwell_ms))

    return {
        zone_id: sum(values) / len(values)
        for zone_id, values in dwell_by_zone.items()
        if values
    }


def current_queue_depth(events: list[dict[str, Any]]) -> int:
    queue_events = [
        event
        for event in events
        if event.get("event_type") in {"BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON"}
        and isinstance(event.get("metadata"), dict)
        and event["metadata"].get("queue_depth") is not None
        and event.get("timestamp") is not None
    ]

    if not queue_events:
        return 0

    latest = max(queue_events, key=lambda event: as_utc(event["timestamp"]))
    return int(latest["metadata"]["queue_depth"])


def rate(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0

    return round(numerator / denominator, 4)


def metrics_for_store(events: list[dict[str, Any]], transactions: list[dict[str, Any]]) -> dict[str, Any]:
    events = non_staff_events(events)
    visitors = event_visitor_ids(events)
    queue_visitors = event_visitor_ids(events, {"BILLING_QUEUE_JOIN"})
    abandoned_visitors = event_visitor_ids(events, {"BILLING_QUEUE_ABANDON"})
    converted = converted_visitors(events, transactions)

    return {
        "unique_visitors": len(visitors),
        "conversion_rate": rate(len(converted), len(visitors)),
        "avg_dwell_per_zone": average_dwell_per_zone(events),
        "current_queue_depth": current_queue_depth(events),
        "abandonment_rate": rate(len(abandoned_visitors), len(queue_visitors)),
    }


def funnel_for_store(events: list[dict[str, Any]], transactions: list[dict[str, Any]]) -> dict[str, Any]:
    events = non_staff_events(events)
    entries = event_visitor_ids(events, {"ENTRY", "REENTRY"})
    zone_visits = event_visitor_ids(events, {"ZONE_ENTER", "ZONE_DWELL", "ZONE_EXIT"})
    billing_queue = event_visitor_ids(events, {"BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON"})
    purchases = converted_visitors(events, transactions)

    return {
        "entries": len(entries),
        "zone_visits": len(zone_visits),
        "billing_queue": len(billing_queue),
        "purchases": len(purchases),
        "dropoff_percentages": {
            "entry_to_zone": round((1 - rate(len(zone_visits & entries), len(entries))) * 100, 2),
            "zone_to_billing": round((1 - rate(len(billing_queue & zone_visits), len(zone_visits))) * 100, 2),
            "billing_to_purchase": round((1 - rate(len(purchases & billing_queue), len(billing_queue))) * 100, 2),
        },
    }


def effective_zone_values(zone: dict[str, Any] | None) -> tuple[str | None, str | None]:
    if not zone:
        return None, None

    return zone.get("final_name") or zone.get("ai_name"), zone.get("final_category") or zone.get("ai_category")


def heatmap_for_store(events: list[dict[str, Any]], zones: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    events = non_staff_events(events)
    zones_by_id = {zone["zone_id"]: zone for zone in zones or [] if zone.get("zone_id")}
    sessions = event_visitor_ids(events, {"ENTRY", "REENTRY", "ZONE_ENTER", "BILLING_QUEUE_JOIN"})
    zone_visitors: dict[str, set[str]] = defaultdict(set)
    zone_dwells: dict[str, list[int]] = defaultdict(list)

    for event in events:
        zone_id = event.get("zone_id")

        if not zone_id:
            continue

        if event.get("event_type") in {"ZONE_ENTER", "ZONE_DWELL"}:
            zone_visitors[zone_id].add(event["visitor_id"])

        if event.get("event_type") == "ZONE_DWELL" and event.get("dwell_ms") is not None:
            zone_dwells[zone_id].append(int(event["dwell_ms"]))

    max_visits = max((len(visitors) for visitors in zone_visitors.values()), default=0)
    heatmap = []

    for zone_id in sorted(set(zone_visitors) | set(zone_dwells)):
        zone_name, zone_category = effective_zone_values(zones_by_id.get(zone_id))
        visit_count = len(zone_visitors.get(zone_id, set()))
        dwell_values = zone_dwells.get(zone_id, [])
        avg_dwell = sum(dwell_values) / len(dwell_values) if dwell_values else 0.0
        normalized_score = round((visit_count / max_visits) * 100, 2) if max_visits else 0.0
        heatmap.append(
            {
                "zone_id": zone_id,
                "zone_name": zone_name,
                "zone_category": zone_category,
                "visit_count": visit_count,
                "avg_dwell_ms": avg_dwell,
                "normalized_score": normalized_score,
                "data_confidence": "LOW" if len(sessions) < 20 else "OK",
            }
        )

    return heatmap


def anomalies_for_store(events: list[dict[str, Any]], transactions: list[dict[str, Any]]) -> list[dict[str, str]]:
    metrics = metrics_for_store(events, transactions)
    heatmap = heatmap_for_store(events)
    anomalies = []

    if metrics["current_queue_depth"] >= 10:
        anomalies.append(
            {
                "type": "queue_spike",
                "severity": "CRITICAL" if metrics["current_queue_depth"] >= 15 else "WARN",
                "message": f"Billing queue depth is {metrics['current_queue_depth']}.",
                "suggested_action": "Open another billing counter or redirect staff to checkout.",
            }
        )

    if metrics["unique_visitors"] >= 5 and metrics["conversion_rate"] < 0.1:
        anomalies.append(
            {
                "type": "conversion_drop",
                "severity": "WARN",
                "message": "Conversion rate is below 10% for the current event set.",
                "suggested_action": "Review billing wait times, staff coverage, and merchandising near checkout.",
            }
        )

    for zone in heatmap:
        if zone["visit_count"] == 0 or zone["normalized_score"] < 10:
            anomalies.append(
                {
                    "type": "dead_zone",
                    "severity": "INFO",
                    "message": f"Zone {zone['zone_id']} has very low visitor activity.",
                    "suggested_action": "Inspect camera coverage and consider moving high-interest SKUs into this zone.",
                }
            )

    return anomalies


def stale_feed_warnings(last_events: dict[str, datetime], now: datetime | None = None) -> list[dict[str, str]]:
    now = now or datetime.now(timezone.utc)
    warnings = []

    for store_id, timestamp in last_events.items():
        if as_utc(now) - as_utc(timestamp) > STALE_FEED_WINDOW:
            warnings.append(
                {
                    "type": "STALE_FEED",
                    "store_id": store_id,
                    "message": "No events received for more than 10 minutes.",
                }
            )

    return warnings
