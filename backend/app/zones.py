from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import request as urlrequest
from uuid import uuid4

from app.vision_layout import _env, extract_first_frame


logger = logging.getLogger(__name__)

ZONE_UNDERSTANDING_PROMPT = """Analyze this cropped retail CCTV zone image and return only JSON.
Identify the retail section, visible brands, likely business category, and a short human-friendly zone name.
Return this exact shape:
{
  "zone_name": "...",
  "zone_category": "...",
  "confidence": 0.0,
  "reasoning": "..."
}
"""


def generate_zone_records(
    *,
    video_path: Path,
    store_id: str,
    camera_id: str,
    zones: list[dict[str, Any]],
    snapshot_root: Path,
) -> list[dict[str, Any]]:
    if not zones:
        return []

    try:
        frame_path = extract_first_frame(video_path)
    except Exception as exc:
        logger.warning("Could not extract zone snapshots for %s: %s", video_path, exc)
        return []

    records = []
    for zone in zones:
        try:
            snapshot_path = save_zone_snapshot(
                frame_path=frame_path,
                store_id=store_id,
                camera_id=camera_id,
                zone=zone,
                snapshot_root=snapshot_root,
            )
            ai_values = layout_zone_understanding(zone)
            now = datetime.now(timezone.utc).isoformat()
            zone_id = str(zone["zone_id"])
            records.append(
                {
                    "zone_id": zone_id,
                    "store_id": store_id,
                    "camera_id": camera_id,
                    "snapshot_url": zone_snapshot_url(store_id, snapshot_path.name),
                    "ai_name": ai_values["zone_name"],
                    "ai_category": ai_values["zone_category"],
                    "ai_confidence": ai_values["confidence"],
                    "ai_reasoning": ai_values["reasoning"],
                    "final_name": None,
                    "final_category": None,
                    "status": "AUTO_APPROVED",
                    "created_at": now,
                    "updated_at": now,
                }
            )
        except Exception as exc:
            logger.warning("Could not generate zone record for %s/%s: %s", camera_id, zone.get("zone_id"), exc)

    return records


def layout_zone_understanding(zone: dict[str, Any]) -> dict[str, Any]:
    return {
        "zone_name": zone.get("zone_name") or str(zone.get("zone_id") or "Zone"),
        "zone_category": zone.get("category") or "Uncategorized",
        "confidence": float(zone.get("confidence") or 0.0),
        "reasoning": "Generated from the first-frame layout analysis.",
    }


def save_zone_snapshot(
    *,
    frame_path: Path,
    store_id: str,
    camera_id: str,
    zone: dict[str, Any],
    snapshot_root: Path,
) -> Path:
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("Install opencv-python and numpy to save zone snapshots") from exc

    frame = cv2.imread(str(frame_path))
    if frame is None:
        raise RuntimeError(f"Could not read first frame image {frame_path}")

    polygon = zone.get("polygon") or []
    if len(polygon) < 3:
        raise ValueError("Zone polygon must have at least three points")

    points = np.array([[int(point[0]), int(point[1])] for point in polygon], dtype=np.int32)
    x, y, width, height = cv2.boundingRect(points)
    mask = np.zeros(frame.shape[:2], dtype=np.uint8)
    cv2.fillPoly(mask, [points], 255)
    masked = cv2.bitwise_and(frame, frame, mask=mask)
    crop = masked[y : y + height, x : x + width]

    if crop.size == 0:
        raise RuntimeError("Zone crop is empty")

    output_dir = snapshot_root / store_id
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{camera_id}_{zone['zone_id']}_{uuid4().hex}.jpg"
    output_path = output_dir / filename

    if not cv2.imwrite(str(output_path), crop):
        raise RuntimeError(f"Could not write zone snapshot {output_path}")

    return output_path


def understand_zone_snapshot(snapshot_path: Path, zone: dict[str, Any]) -> dict[str, Any]:
    try:
        response = call_zone_vision_llm(snapshot_path)
        parsed = parse_zone_understanding(response)
    except Exception as exc:
        logger.warning("Using layout-derived zone understanding for %s: %s", snapshot_path, exc)
        parsed = {
            "zone_name": zone.get("zone_name") or str(zone.get("zone_id") or "Zone"),
            "zone_category": zone.get("category") or "Uncategorized",
            "confidence": float(zone.get("confidence") or 0.0),
            "reasoning": "Fallback from first-frame layout detection.",
        }

    return parsed


def call_zone_vision_llm(image_path: Path) -> Any:
    provider = (_env("VISION_LLM_PROVIDER", "openai") or "openai").strip().lower()
    model_name = _env("VISION_MODEL_NAME")

    if provider == "openai":
        return _call_openai_with_prompt(image_path, model_name or "gpt-4.1-mini", ZONE_UNDERSTANDING_PROMPT)

    if provider == "gemini":
        return _call_gemini_with_prompt(image_path, model_name or "gemini-1.5-flash", ZONE_UNDERSTANDING_PROMPT)

    raise RuntimeError(f"Unsupported VISION_LLM_PROVIDER: {provider}")


def parse_zone_understanding(response: Any) -> dict[str, Any]:
    text = response if isinstance(response, str) else json.dumps(response)
    if isinstance(response, dict):
        choices = response.get("choices") or []
        if choices:
            text = choices[0].get("message", {}).get("content", "")
        candidates = response.get("candidates") or []
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            text = "".join(part.get("text", "") for part in parts)

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Zone Vision LLM response did not contain JSON")

    payload = json.loads(text[start : end + 1])
    return {
        "zone_name": str(payload.get("zone_name") or "Zone"),
        "zone_category": str(payload.get("zone_category") or "Uncategorized"),
        "confidence": max(0.0, min(1.0, float(payload.get("confidence") or 0.0))),
        "reasoning": str(payload.get("reasoning") or ""),
    }


def post_zone_records(api_url: str, records: list[dict[str, Any]]) -> None:
    if not records:
        return

    ingest_url = f"{api_url.rstrip('/')}/zones/ingest"
    body = json.dumps({"zones": records}).encode("utf-8")
    req = urlrequest.Request(
        ingest_url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urlrequest.urlopen(req, timeout=30) as response:
        response.read()


def zone_snapshot_url(store_id: str, filename: str) -> str:
    return f"/zone-snapshots/{store_id}/{filename}"


def _call_openai_with_prompt(image_path: Path, model_name: str, prompt: str) -> dict[str, Any]:
    api_key = _env("OPENAI_API_KEY")

    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required for VISION_LLM_PROVIDER=openai")

    image_data = base64.b64encode(image_path.read_bytes()).decode("ascii")
    payload = {
        "model": model_name,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_data}"}},
                ],
            }
        ],
        "response_format": {"type": "json_object"},
    }
    req = urlrequest.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )

    with urlrequest.urlopen(req, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def _call_gemini_with_prompt(image_path: Path, model_name: str, prompt: str) -> dict[str, Any]:
    api_key = _env("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required for VISION_LLM_PROVIDER=gemini")

    image_data = base64.b64encode(image_path.read_bytes()).decode("ascii")
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {"inline_data": {"mime_type": "image/jpeg", "data": image_data}},
                ]
            }
        ],
        "generationConfig": {"response_mime_type": "application/json"},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
    req = urlrequest.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")

    with urlrequest.urlopen(req, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))
