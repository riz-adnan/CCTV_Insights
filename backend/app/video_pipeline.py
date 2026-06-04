from __future__ import annotations

import argparse
import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib import request as urlrequest
from uuid import uuid4

from app.vision_layout import get_or_generate_layout, line_crossed, point_in_polygon
from app.zones import generate_zone_records, post_zone_records


EVENT_BATCH_SIZE = 100
APPEARANCE_MATCH_THRESHOLD = 55.0
STAFF_COLOR_THRESHOLD = 70.0
IDENTITY_ACTIVE_WINDOW_MS = 2000
logger = logging.getLogger(__name__)


def camera_id_from_path(path: Path) -> str:
    name = path.name.lower()

    if name.startswith("entry_cam"):
        return "entry_cam"

    if name.startswith("billing_cam"):
        return "billing_cam"

    if name.startswith("rest_all_cam"):
        return path.stem

    return path.stem


def event_payload(
    *,
    store_id: str,
    camera_id: str,
    visitor_id: str,
    event_type: str,
    timestamp: datetime,
    zone_id: str | None,
    confidence: float,
    dwell_ms: int | None = None,
    queue_depth: int | None = None,
    sku_zone: str | None = None,
    brand: str | None = None,
    category: str | None = None,
    zone_name: str | None = None,
    vision_confidence: float | None = None,
    session_seq: int = 1,
    entry_count: int | None = None,
    crossing_direction: str | None = None,
    source_crossing: str | None = None,
    is_staff: bool = False,
    appearance_distance: float | None = None,
    staff_uniform_match: str | None = None,
) -> dict[str, Any]:
    return {
        "event_id": uuid4().hex,
        "store_id": store_id,
        "camera_id": camera_id,
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": timestamp.isoformat(),
        "zone_id": zone_id,
        "dwell_ms": dwell_ms,
        "is_staff": is_staff,
        "confidence": round(confidence, 4),
        "metadata": {
            "queue_depth": queue_depth,
            # Brand/category/zone_name come from first-frame Vision LLM layout detection.
            "brand": brand,
            "category": category,
            "zone_name": zone_name,
            "sku_zone": sku_zone,
            "vision_confidence": vision_confidence,
            "session_seq": session_seq,
            "entry_count": entry_count,
            "crossing_direction": crossing_direction,
            "source_crossing": source_crossing,
            "appearance_distance": appearance_distance,
            "staff_uniform_match": staff_uniform_match,
        },
    }


def post_batches(api_url: str, events: list[dict[str, Any]]) -> None:
    ingest_url = f"{api_url.rstrip('/')}/events/ingest"

    for start in range(0, len(events), EVENT_BATCH_SIZE):
        batch = events[start : start + EVENT_BATCH_SIZE]
        body = json.dumps({"events": batch}).encode("utf-8")
        req = urlrequest.Request(
            ingest_url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with urlrequest.urlopen(req, timeout=30) as response:
            response.read()


def process_video(
    path: Path,
    store_id: str,
    model: Any,
    layout: dict[str, Any],
    identity_registry: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    camera_id = camera_id_from_path(path)
    camera_type = layout["camera_type"]
    entry_line = layout.get("entry_line")
    zones = layout.get("zones") or []
    events: list[dict[str, Any]] = []
    track_state: dict[int, dict[str, Any]] = {}
    active_billing_tracks: set[int] = set()
    identity_registry = identity_registry if identity_registry is not None else {}
    start_time = datetime.now(timezone.utc)

    results = model.track(
        source=str(path),
        tracker="bytetrack.yaml",
        stream=True,
        persist=True,
        classes=[0],
        verbose=False,
    )

    for frame_index, result in enumerate(results):
        frame_time = start_time + timedelta(milliseconds=frame_index * 33)
        seen_this_frame: set[int] = set()
        boxes = getattr(result, "boxes", None)

        if boxes is None or boxes.id is None:
            close_inactive_tracks(
                events=events,
                track_state=track_state,
                active_billing_tracks=active_billing_tracks,
                seen_this_frame=seen_this_frame,
                store_id=store_id,
                camera_id=camera_id,
                camera_type=camera_type,
            )
            continue

        frame = getattr(result, "orig_img", None)

        for box, track_id, confidence in zip(boxes.xyxy.tolist(), boxes.id.int().tolist(), boxes.conf.tolist()):
            seen_this_frame.add(track_id)
            center_point = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
            appearance = appearance_signature(frame, box)
            staff_match = staff_uniform_match(appearance, layout.get("staff_uniform"))
            is_staff = staff_match is not None
            state = track_state.setdefault(
                track_id,
                {
                    "visitor_id": f"{store_id}:{camera_id}:track:{track_id}",
                    "identity_key": None,
                    "first_seen": frame_time,
                    "last_seen": frame_time,
                    "last_point": center_point,
                    "active_zones": {},
                    "entry_emitted": False,
                    "is_staff": False,
                    "staff_uniform_match": None,
                },
            )
            state["is_staff"] = state["is_staff"] or is_staff
            state["staff_uniform_match"] = state["staff_uniform_match"] or staff_match

            if state["identity_key"] is None:
                identity = resolve_identity(
                    registry=identity_registry,
                    store_id=store_id,
                    camera_id=camera_id,
                    track_id=track_id,
                    appearance=appearance,
                    timestamp=frame_time,
                )
                state["identity_key"] = identity["identity_key"]
                state["visitor_id"] = identity["visitor_id"]
            else:
                identity = identity_registry[state["identity_key"]]
                update_identity(identity, appearance, frame_time)

            visitor_id = state["visitor_id"]

            if camera_type == "entry" and entry_line:
                # Entry/exit is no longer tied to frame_height / 2; the track segment must cross
                # the line found by the Vision LLM, then its movement direction chooses the event.
                crossing = line_crossed(state["last_point"], center_point, entry_line)

                if crossing and not state["is_staff"]:
                    if crossing == "exit":
                        events.append(
                            event_payload(
                                store_id=store_id,
                                camera_id=camera_id,
                                visitor_id=visitor_id,
                                event_type="EXIT",
                                timestamp=frame_time,
                                zone_id="entry",
                                confidence=confidence,
                                zone_name=entry_line.get("name"),
                                vision_confidence=entry_line.get("confidence"),
                                session_seq=identity["entry_count"] + 1,
                                crossing_direction=crossing,
                                is_staff=state["is_staff"],
                                staff_uniform_match=state["staff_uniform_match"],
                            )
                        )

                    event_type, entry_count = next_entry_event(identity)
                    events.append(
                        event_payload(
                            store_id=store_id,
                            camera_id=camera_id,
                            visitor_id=visitor_id,
                            event_type=event_type,
                            timestamp=frame_time,
                            zone_id="entry",
                            confidence=confidence,
                            zone_name=entry_line.get("name"),
                            vision_confidence=entry_line.get("confidence"),
                            session_seq=entry_count,
                            entry_count=entry_count,
                            crossing_direction=crossing,
                            source_crossing=crossing,
                            is_staff=state["is_staff"],
                            appearance_distance=identity.get("last_distance"),
                            staff_uniform_match=state["staff_uniform_match"],
                        )
                    )
                    state["entry_emitted"] = True

            elif camera_type in {"billing", "zone"}:
                if state["is_staff"]:
                    state["last_point"] = center_point
                    state["last_seen"] = frame_time
                    continue

                current_zone_ids = set()

                # Polygon zone detection checks the tracked person's center point against every
                # LLM-detected retail polygon instead of deriving zone_id from the camera name.
                for zone in zones:
                    if not point_in_polygon(center_point, zone["polygon"]):
                        continue

                    zone_id = zone["zone_id"]
                    current_zone_ids.add(zone_id)
                    active_zone = state["active_zones"].setdefault(
                        zone_id,
                        {"first_seen": frame_time, "last_seen": frame_time, "zone": zone},
                    )
                    active_zone["last_seen"] = frame_time

                    if active_zone["first_seen"] == frame_time:
                        if camera_type == "billing" and track_id not in active_billing_tracks:
                            active_billing_tracks.add(track_id)
                            events.append(
                                event_payload(
                                    store_id=store_id,
                                    camera_id=camera_id,
                                    visitor_id=visitor_id,
                                    event_type="BILLING_QUEUE_JOIN",
                                    timestamp=frame_time,
                                    zone_id=zone_id,
                                    confidence=confidence,
                                    queue_depth=len(active_billing_tracks),
                                    sku_zone=zone_id,
                                    brand=zone.get("brand"),
                                    category=zone.get("category"),
                                    zone_name=zone.get("zone_name"),
                                    vision_confidence=zone.get("confidence"),
                                    is_staff=state["is_staff"],
                                )
                            )
                        elif camera_type == "zone":
                            events.append(
                                event_payload(
                                    store_id=store_id,
                                    camera_id=camera_id,
                                    visitor_id=visitor_id,
                                    event_type="ZONE_ENTER",
                                    timestamp=frame_time,
                                    zone_id=zone_id,
                                    confidence=confidence,
                                    sku_zone=zone_id,
                                    brand=zone.get("brand"),
                                    category=zone.get("category"),
                                    zone_name=zone.get("zone_name"),
                                    vision_confidence=zone.get("confidence"),
                                    is_staff=state["is_staff"],
                                )
                            )

                for zone_id in list(state["active_zones"]):
                    if zone_id in current_zone_ids:
                        continue

                    active_zone = state["active_zones"].pop(zone_id)
                    if camera_type == "zone":
                        events.extend(
                            zone_exit_events(
                                store_id=store_id,
                                camera_id=camera_id,
                                visitor_id=visitor_id,
                                active_zone=active_zone,
                                confidence=confidence,
                            )
                        )
                    elif camera_type == "billing" and not state["active_zones"]:
                        active_billing_tracks.discard(track_id)

            state["last_point"] = center_point
            state["last_seen"] = frame_time

        close_inactive_tracks(
            events=events,
            track_state=track_state,
            active_billing_tracks=active_billing_tracks,
            seen_this_frame=seen_this_frame,
            store_id=store_id,
            camera_id=camera_id,
            camera_type=camera_type,
        )

    for state in track_state.values():
        visitor_id = state["visitor_id"]

        for active_zone in state["active_zones"].values():
            if camera_type == "zone":
                # If a person disappears while still inside a polygon, close out dwell and exit.
                events.extend(
                    zone_exit_events(
                        store_id=store_id,
                        camera_id=camera_id,
                        visitor_id=visitor_id,
                        active_zone=active_zone,
                        confidence=0.75,
                    )
                )

    return events


def resolve_identity(
    *,
    registry: dict[str, dict[str, Any]],
    store_id: str,
    camera_id: str,
    track_id: int,
    appearance: tuple[float, float, float] | None,
    timestamp: datetime,
) -> dict[str, Any]:
    best_key = None
    best_distance = None

    if appearance is not None:
        for key, identity in registry.items():
            signature = identity.get("appearance")
            if signature is None:
                continue
            if f"{camera_id}:{track_id}" not in identity["track_ids"] and identity_active(identity, timestamp):
                continue

            distance = color_distance(appearance, signature)
            if distance <= APPEARANCE_MATCH_THRESHOLD and (best_distance is None or distance < best_distance):
                best_key = key
                best_distance = distance

    if best_key is None:
        best_key = uuid4().hex
        registry[best_key] = {
            "identity_key": best_key,
            "visitor_id": f"{store_id}:person:{best_key}",
            "camera_id": camera_id,
            "track_ids": set(),
            "appearance": appearance,
            "entry_count": 0,
            "first_seen": timestamp,
            "last_seen": timestamp,
            "last_distance": None,
        }

    identity = registry[best_key]
    identity["track_ids"].add(f"{camera_id}:{track_id}")
    identity["last_distance"] = best_distance
    update_identity(identity, appearance, timestamp)
    return identity


def update_identity(
    identity: dict[str, Any],
    appearance: tuple[float, float, float] | None,
    timestamp: datetime,
) -> None:
    if appearance is not None:
        existing = identity.get("appearance")
        if existing is None:
            identity["appearance"] = appearance
        else:
            identity["appearance"] = tuple((existing[index] * 0.8) + (appearance[index] * 0.2) for index in range(3))

    identity["last_seen"] = timestamp


def next_entry_event(identity: dict[str, Any]) -> tuple[str, int]:
    identity["entry_count"] = int(identity.get("entry_count") or 0) + 1
    return ("ENTRY" if identity["entry_count"] == 1 else "REENTRY", identity["entry_count"])


def identity_active(identity: dict[str, Any], timestamp: datetime) -> bool:
    last_seen = identity.get("last_seen")

    if not isinstance(last_seen, datetime):
        return False

    return (timestamp - last_seen).total_seconds() * 1000 <= IDENTITY_ACTIVE_WINDOW_MS


def appearance_signature(frame: Any, box: list[float]) -> tuple[float, float, float] | None:
    if frame is None:
        return None

    try:
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = [int(value) for value in box]
        x1 = max(0, min(width - 1, x1))
        x2 = max(x1 + 1, min(width, x2))
        y1 = max(0, min(height - 1, y1))
        y2 = max(y1 + 1, min(height, y2))
        torso_y1 = y1 + int((y2 - y1) * 0.2)
        torso_y2 = y1 + int((y2 - y1) * 0.65)
        crop = frame[torso_y1:torso_y2, x1:x2]

        if crop.size == 0:
            return None

        mean_bgr = crop.reshape(-1, crop.shape[-1]).mean(axis=0)
        return (float(mean_bgr[2]), float(mean_bgr[1]), float(mean_bgr[0]))
    except Exception:
        return None


def staff_uniform_match(
    appearance: tuple[float, float, float] | None,
    staff_uniform: dict[str, Any] | None,
) -> str | None:
    if appearance is None or not isinstance(staff_uniform, dict):
        return None

    for color in staff_uniform.get("colors") or []:
        rgb = color.get("rgb")
        if not rgb or len(rgb) != 3:
            continue

        if color_distance(appearance, tuple(float(value) for value in rgb)) <= STAFF_COLOR_THRESHOLD:
            return str(color.get("name") or staff_uniform.get("description") or "staff_uniform")

    return None


def color_distance(left: tuple[float, float, float], right: tuple[float, float, float]) -> float:
    return sum((left[index] - right[index]) ** 2 for index in range(3)) ** 0.5


def close_inactive_tracks(
    *,
    events: list[dict[str, Any]],
    track_state: dict[int, dict[str, Any]],
    active_billing_tracks: set[int],
    seen_this_frame: set[int],
    store_id: str,
    camera_id: str,
    camera_type: str,
) -> None:
    for track_id, state in track_state.items():
        if track_id in seen_this_frame:
            continue

        if camera_type == "billing":
            active_billing_tracks.discard(track_id)

        if camera_type != "zone":
            continue

        for zone_id in list(state["active_zones"]):
            active_zone = state["active_zones"].pop(zone_id)
            events.extend(
                zone_exit_events(
                    store_id=store_id,
                    camera_id=camera_id,
                    visitor_id=state["visitor_id"],
                    active_zone=active_zone,
                    confidence=0.75,
                )
            )


def zone_exit_events(
    *,
    store_id: str,
    camera_id: str,
    visitor_id: str,
    active_zone: dict[str, Any],
    confidence: float,
) -> list[dict[str, Any]]:
    zone = active_zone["zone"]
    zone_id = zone["zone_id"]
    last_seen = active_zone["last_seen"]
    dwell_ms = int((last_seen - active_zone["first_seen"]).total_seconds() * 1000)

    # Dwell and exit events carry the same LLM-derived retail attributes as ZONE_ENTER.
    metadata = {
        "sku_zone": zone_id,
        "brand": zone.get("brand"),
        "category": zone.get("category"),
        "zone_name": zone.get("zone_name"),
        "vision_confidence": zone.get("confidence"),
    }

    return [
        event_payload(
            store_id=store_id,
            camera_id=camera_id,
            visitor_id=visitor_id,
            event_type="ZONE_DWELL",
            timestamp=last_seen,
            zone_id=zone_id,
            confidence=confidence,
            dwell_ms=dwell_ms,
            **metadata,
        ),
        event_payload(
            store_id=store_id,
            camera_id=camera_id,
            visitor_id=visitor_id,
            event_type="ZONE_EXIT",
            timestamp=last_seen,
            zone_id=zone_id,
            confidence=confidence,
            **metadata,
        ),
    ]


def process_upload(upload_dir: Path, store_id: str, api_url: str | None) -> Path:
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError("Install ultralytics to run the video pipeline: pip install ultralytics") from exc

    model = YOLO("yolov8n.pt")
    events_by_video: dict[str, int] = defaultdict(int)
    all_events: list[dict[str, Any]] = []
    identity_registry: dict[str, dict[str, Any]] = {}
    snapshot_root = upload_dir.parents[2] / "zones" if len(upload_dir.parents) >= 3 else upload_dir / "zones"

    for path in sorted(upload_dir.glob("*")):
        if path.suffix.lower() not in {".mp4", ".mov", ".avi", ".mkv"}:
            continue

        layout = get_or_generate_layout(path, camera_id_from_path(path))
        if layout.get("fallback"):
            logger.warning("Vision layout fallback in use for %s", path)

        zone_records = generate_zone_records(
            video_path=path,
            store_id=store_id,
            camera_id=camera_id_from_path(path),
            zones=layout.get("zones") or [],
            snapshot_root=snapshot_root,
        )
        if api_url:
            post_zone_records(api_url, zone_records)

        video_events = process_video(path, store_id, model, layout, identity_registry)
        events_by_video[path.name] = len(video_events)
        all_events.extend(video_events)

    output_path = upload_dir / "events.jsonl"

    with output_path.open("w", encoding="utf-8") as output:
        for event in all_events:
            output.write(json.dumps(event) + "\n")

    if api_url:
        post_batches(api_url, all_events)

    print(json.dumps({"events": len(all_events), "events_by_video": events_by_video, "output": str(output_path)}, indent=2))
    return output_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Process uploaded CCTV videos into structured store events.")
    parser.add_argument("upload_dir", type=Path)
    parser.add_argument("--store-id", required=True)
    parser.add_argument("--api-url", default="http://localhost:8000")
    args = parser.parse_args()

    process_upload(args.upload_dir, args.store_id, args.api_url)


if __name__ == "__main__":
    main()
