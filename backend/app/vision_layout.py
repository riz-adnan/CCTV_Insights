from __future__ import annotations

import base64
import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib import request as urlrequest

from app.config import get_settings


logger = logging.getLogger(__name__)


LAYOUT_PROMPT = """Analyze this retail CCTV first frame and return only JSON.
Detect whether the camera is an entry, billing, or zone camera.
For entry cameras, return an entry_line with two points and entry/exit directions.
For billing or zone cameras, return retail zones with polygon coordinates.
Also inspect visible staff in the first frame and return likely staff uniform colors.
Use this exact shape:
{
  "camera_type": "entry|billing|zone",
  "entry_line": null,
  "staff_uniform": {
    "description": "Short uniform description or null",
    "colors": [
      {"name": "black shirt", "rgb": [0, 0, 0], "confidence": 0.0}
    ],
    "confidence": 0.0
  },
  "zones": [
    {
      "zone_id": "machine_readable_id",
      "zone_name": "Human Name",
      "brand": "Brand or null",
      "category": "Category or null",
      "polygon": [[x, y], [x, y], [x, y], [x, y]],
      "confidence": 0.0
    }
  ]
}
"""


def extract_first_frame(video_path: Path) -> Path:
    """Extract the first frame so a Vision LLM can infer camera layout before tracking."""
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("Install opencv-python to extract CCTV first frames") from exc

    image_path = video_path.with_name(f"{video_path.name}.first_frame.jpg")
    capture = cv2.VideoCapture(str(video_path))

    try:
        ok, frame = capture.read()
    finally:
        capture.release()

    if not ok or frame is None:
        raise RuntimeError(f"Could not read first frame from {video_path}")

    if not cv2.imwrite(str(image_path), frame):
        raise RuntimeError(f"Could not write first frame to {image_path}")

    return image_path


def call_vision_llm(image_path: Path) -> Any:
    provider = _env("VISION_LLM_PROVIDER", "gemini").strip().lower()
    model_name = _env("VISION_MODEL_NAME")

    if provider == "openai":
        return _call_openai(image_path, model_name or "gpt-4.1-mini")

    if provider == "gemini":
        return _call_gemini(image_path, model_name or "gemini-1.5-flash")

    raise RuntimeError(f"Unsupported VISION_LLM_PROVIDER: {provider}")


def parse_layout_response(response: Any) -> dict[str, Any]:
    if isinstance(response, dict) and "camera_type" in response:
        return _normalize_layout(response)

    text = _extract_text(response)
    match = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if match:
        text = match.group(1)

    start = text.find("{")
    end = text.rfind("}")

    if start == -1 or end == -1:
        raise ValueError("Vision LLM response did not contain JSON")

    return _normalize_layout(json.loads(text[start : end + 1]))


def point_in_polygon(point: tuple[float, float], polygon: list[list[float]]) -> bool:
    """Return True when a tracked person's center point is inside a detected zone polygon."""
    x, y = point
    inside = False
    count = len(polygon)

    if count < 3:
        return False

    j = count - 1
    for i in range(count):
        xi, yi = polygon[i]
        xj, yj = polygon[j]

        intersects = (yi > y) != (yj > y)
        if intersects:
            x_at_y = ((xj - xi) * (y - yi) / (yj - yi)) + xi
            if x < x_at_y:
                inside = not inside

        j = i

    return inside


def line_crossed(
    previous_point: tuple[float, float],
    current_point: tuple[float, float],
    line: dict[str, Any],
) -> str | None:
    """Detect entry/exit by checking whether a track segment crosses the LLM entry line."""
    points = line.get("points") or []

    if len(points) != 2:
        return None

    line_start = _point(points[0])
    line_end = _point(points[1])

    if not _segments_intersect(previous_point, current_point, line_start, line_end):
        return None

    movement = _movement_direction(previous_point, current_point)

    if movement == line.get("entry_direction"):
        return "entry"

    if movement == line.get("exit_direction"):
        return "exit"

    return None


def fallback_layout(video_path: Path, camera_id: str) -> dict[str, Any]:
    print("fallback ke andar")
    width, height = _video_dimensions(video_path)

    if camera_id == "entry_cam":
        return {
            "camera_type": "entry",
            "entry_line": {
                "line_id": "fallback_entry_line",
                "name": "Fallback Entry Line",
                "points": [[0, height / 2], [width, height / 2]],
                "entry_direction": "down",
                "exit_direction": "up",
                "confidence": 0.0,
            },
            "zones": [],
            "staff_uniform": {"description": None, "colors": [], "confidence": 0.0},
            "fallback": True,
        }

    zone_id = "billing" if camera_id == "billing_cam" else camera_id
    zone_name = "Billing" if camera_id == "billing_cam" else camera_id.replace("_", " ").title()

    return {
        "camera_type": "billing" if camera_id == "billing_cam" else "zone",
        "entry_line": None,
        "staff_uniform": {"description": None, "colors": [], "confidence": 0.0},
        "zones": [
            {
                "zone_id": zone_id,
                "zone_name": zone_name,
                "brand": None,
                "category": None,
                "polygon": [[0, 0], [width, 0], [width, height], [0, height]],
                "confidence": 0.0,
            }
        ],
        "fallback": True,
    }


def get_or_generate_layout(video_path: Path, camera_id: str) -> dict[str, Any]:
    layout_path = video_path.with_name(f"{video_path.name}.layout.json")

    if layout_path.exists():
        return _normalize_layout(json.loads(layout_path.read_text(encoding="utf-8")))

    try:
        image_path = extract_first_frame(video_path)
        response = call_vision_llm(image_path)
        print("response: ", response)
        layout = parse_layout_response(response)
    except Exception as exc:
        logger.warning("Using fallback layout for %s: %s", video_path, exc)
        layout = fallback_layout(video_path, camera_id)

    layout_path.write_text(json.dumps(layout, indent=2), encoding="utf-8")
    return layout


def _call_openai(image_path: Path, model_name: str) -> dict[str, Any]:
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
                    {"type": "text", "text": LAYOUT_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{image_data}"},
                    },
                ],
            }
        ],
        "response_format": {"type": "json_object"},
    }
    req = urlrequest.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    with urlrequest.urlopen(req, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def _call_gemini(image_path: Path, model_name: str) -> dict[str, Any]:
    print(f"\n[GEMINI] Called")
    print(f"[GEMINI] Image: {image_path}")
    api_key = _env("GEMINI_API_KEY")


    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required for VISION_LLM_PROVIDER=gemini")
    

    image_data = base64.b64encode(image_path.read_bytes()).decode("ascii")
    print(" image_data: ", image_data)
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": LAYOUT_PROMPT},
                    {"inline_data": {"mime_type": "image/jpeg", "data": image_data}},
                ]
            }
        ],
        "generationConfig": {"response_mime_type": "application/json"},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
    req = urlrequest.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    

    

    with urlrequest.urlopen(req, timeout=60) as response:
        raw_response = response.read().decode("utf-8")
        print("\n========== GEMINI RAW RESPONSE ==========")
        print("=========================================\n")
        return json.loads(response.read().decode("utf-8"))


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)

    if value:
        return value.strip()

    settings_value = getattr(get_settings(), name.lower(), default)

    if isinstance(settings_value, str):
        return settings_value.strip()

    return settings_value


def _extract_text(response: Any) -> str:
    if isinstance(response, str):
        return response

    if not isinstance(response, dict):
        raise TypeError("Unsupported Vision LLM response type")

    choices = response.get("choices") or []
    if choices:
        content = choices[0].get("message", {}).get("content", "")
        if isinstance(content, str):
            return content

    candidates = response.get("candidates") or []
    if candidates:
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(part.get("text", "") for part in parts)

    output = response.get("output") or []
    chunks: list[str] = []
    for item in output:
        for content in item.get("content", []):
            if content.get("type") in {"output_text", "text"}:
                chunks.append(content.get("text", ""))
    if chunks:
        return "".join(chunks)

    return json.dumps(response)


def _normalize_layout(layout: dict[str, Any]) -> dict[str, Any]:
    camera_type = layout.get("camera_type")

    if camera_type not in {"entry", "billing", "zone"}:
        raise ValueError(f"Unsupported camera_type in layout: {camera_type}")

    zones = []
    for zone in layout.get("zones") or []:
        polygon = [_point(point) for point in zone.get("polygon") or []]
        if len(polygon) < 3:
            continue
        zones.append(
            {
                "zone_id": str(zone.get("zone_id") or "zone"),
                "zone_name": zone.get("zone_name"),
                "brand": zone.get("brand"),
                "category": zone.get("category"),
                "polygon": polygon,
                "confidence": float(zone.get("confidence") or 0.0),
            }
        )

    normalized = {
        "camera_type": camera_type,
        "entry_line": layout.get("entry_line"),
        "staff_uniform": _normalize_staff_uniform(layout.get("staff_uniform")),
        "zones": zones,
    }

    if layout.get("fallback"):
        normalized["fallback"] = True

    return normalized


def _normalize_staff_uniform(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"description": None, "colors": [], "confidence": 0.0}

    colors = []
    for color in value.get("colors") or []:
        if not isinstance(color, dict):
            continue

        rgb = color.get("rgb") or []
        if len(rgb) != 3:
            continue

        colors.append(
            {
                "name": color.get("name"),
                "rgb": [int(max(0, min(255, float(channel)))) for channel in rgb],
                "confidence": float(color.get("confidence") or 0.0),
            }
        )

    return {
        "description": value.get("description"),
        "colors": colors,
        "confidence": float(value.get("confidence") or 0.0),
    }


def _point(value: Any) -> list[float]:
    return [float(value[0]), float(value[1])]


def _movement_direction(previous_point: tuple[float, float], current_point: tuple[float, float]) -> str:
    dx = current_point[0] - previous_point[0]
    dy = current_point[1] - previous_point[1]

    if abs(dy) >= abs(dx):
        return "down" if dy >= 0 else "up"

    return "right" if dx >= 0 else "left"


def _orientation(a: tuple[float, float], b: tuple[float, float], c: list[float] | tuple[float, float]) -> float:
    return (b[1] - a[1]) * (c[0] - b[0]) - (b[0] - a[0]) * (c[1] - b[1])


def _on_segment(
    a: tuple[float, float],
    b: tuple[float, float],
    c: list[float] | tuple[float, float],
) -> bool:
    return min(a[0], c[0]) <= b[0] <= max(a[0], c[0]) and min(a[1], c[1]) <= b[1] <= max(a[1], c[1])


def _segments_intersect(
    a: tuple[float, float],
    b: tuple[float, float],
    c: list[float] | tuple[float, float],
    d: list[float] | tuple[float, float],
) -> bool:
    o1 = _orientation(a, b, c)
    o2 = _orientation(a, b, d)
    o3 = _orientation(tuple(c), tuple(d), a)
    o4 = _orientation(tuple(c), tuple(d), b)

    if o1 == 0 and _on_segment(a, tuple(c), b):
        return True
    if o2 == 0 and _on_segment(a, tuple(d), b):
        return True
    if o3 == 0 and _on_segment(tuple(c), a, tuple(d)):
        return True
    if o4 == 0 and _on_segment(tuple(c), b, tuple(d)):
        return True

    return o1 * o2 < 0 and o3 * o4 < 0


def _video_dimensions(video_path: Path) -> tuple[int, int]:
    try:
        import cv2
    except ImportError:
        return 1280, 720

    capture = cv2.VideoCapture(str(video_path))

    try:
        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1280
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 720
    finally:
        capture.release()

    return width, height
