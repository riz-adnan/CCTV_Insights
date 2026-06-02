from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib import request as urlrequest
from uuid import uuid4


EVENT_BATCH_SIZE = 100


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
    session_seq: int = 1,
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
        "is_staff": False,
        "confidence": round(confidence, 4),
        "metadata": {
            "queue_depth": queue_depth,
            "sku_zone": sku_zone,
            "session_seq": session_seq,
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


def process_video(path: Path, store_id: str, model: Any) -> list[dict[str, Any]]:
    camera_id = camera_id_from_path(path)
    zone_id = camera_id if camera_id not in {"entry_cam", "billing_cam"} else "billing"
    events: list[dict[str, Any]] = []
    track_state: dict[int, dict[str, Any]] = {}
    active_billing_tracks: set[int] = set()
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
        boxes = getattr(result, "boxes", None)

        if boxes is None or boxes.id is None:
            continue

        frame_time = start_time + timedelta(milliseconds=frame_index * 33)
        frame_height = result.orig_shape[0]
        line_y = frame_height / 2
        seen_this_frame: set[int] = set()

        for box, track_id, confidence in zip(boxes.xyxy.tolist(), boxes.id.int().tolist(), boxes.conf.tolist()):
            seen_this_frame.add(track_id)
            visitor_id = f"{store_id}:{camera_id}:{track_id}"
            center_y = (box[1] + box[3]) / 2
            state = track_state.setdefault(
                track_id,
                {
                    "visitor_id": visitor_id,
                    "first_seen": frame_time,
                    "last_seen": frame_time,
                    "last_y": center_y,
                    "entered_zone": False,
                    "entry_emitted": False,
                },
            )

            if camera_id == "entry_cam":
                previous_y = state["last_y"]

                if previous_y < line_y <= center_y and not state["entry_emitted"]:
                    events.append(
                        event_payload(
                            store_id=store_id,
                            camera_id=camera_id,
                            visitor_id=visitor_id,
                            event_type="ENTRY",
                            timestamp=frame_time,
                            zone_id="entry",
                            confidence=confidence,
                        )
                    )
                    state["entry_emitted"] = True
                elif previous_y > line_y >= center_y:
                    events.append(
                        event_payload(
                            store_id=store_id,
                            camera_id=camera_id,
                            visitor_id=visitor_id,
                            event_type="EXIT",
                            timestamp=frame_time,
                            zone_id="entry",
                            confidence=confidence,
                        )
                    )

            elif camera_id == "billing_cam" and track_id not in active_billing_tracks:
                active_billing_tracks.add(track_id)
                events.append(
                    event_payload(
                        store_id=store_id,
                        camera_id=camera_id,
                        visitor_id=visitor_id,
                        event_type="BILLING_QUEUE_JOIN",
                        timestamp=frame_time,
                        zone_id="billing",
                        confidence=confidence,
                        queue_depth=len(active_billing_tracks),
                    )
                )

            elif camera_id != "billing_cam" and not state["entered_zone"]:
                state["entered_zone"] = True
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
                    )
                )

            state["last_y"] = center_y
            state["last_seen"] = frame_time

        if camera_id == "billing_cam":
            active_billing_tracks &= seen_this_frame

    for state in track_state.values():
        visitor_id = state["visitor_id"]
        dwell_ms = int((state["last_seen"] - state["first_seen"]).total_seconds() * 1000)

        if camera_id not in {"entry_cam", "billing_cam"} and state["entered_zone"]:
            events.append(
                event_payload(
                    store_id=store_id,
                    camera_id=camera_id,
                    visitor_id=visitor_id,
                    event_type="ZONE_DWELL",
                    timestamp=state["last_seen"],
                    zone_id=zone_id,
                    confidence=0.75,
                    dwell_ms=dwell_ms,
                    sku_zone=zone_id,
                )
            )
            events.append(
                event_payload(
                    store_id=store_id,
                    camera_id=camera_id,
                    visitor_id=visitor_id,
                    event_type="ZONE_EXIT",
                    timestamp=state["last_seen"],
                    zone_id=zone_id,
                    confidence=0.75,
                    sku_zone=zone_id,
                )
            )

    return events


def process_upload(upload_dir: Path, store_id: str, api_url: str | None) -> Path:
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError("Install ultralytics to run the video pipeline: pip install ultralytics") from exc

    model = YOLO("yolov8n.pt")
    events_by_video: dict[str, int] = defaultdict(int)
    all_events: list[dict[str, Any]] = []

    for path in sorted(upload_dir.glob("*")):
        if path.suffix.lower() not in {".mp4", ".mov", ".avi", ".mkv"}:
            continue

        video_events = process_video(path, store_id, model)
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
