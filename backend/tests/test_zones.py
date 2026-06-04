from pathlib import Path

import app.zones as zones_module


def test_generate_zone_records_uses_layout_values_without_per_zone_llm(monkeypatch, tmp_path):
    monkeypatch.setattr(zones_module, "extract_first_frame", lambda video_path: tmp_path / "frame.jpg")
    monkeypatch.setattr(
        zones_module,
        "save_zone_snapshot",
        lambda **kwargs: tmp_path / "zone.jpg",
    )

    def fail_if_called(*args, **kwargs):
        raise AssertionError("per-zone Vision LLM should not be called")

    monkeypatch.setattr(zones_module, "understand_zone_snapshot", fail_if_called)

    records = zones_module.generate_zone_records(
        video_path=Path("rest_all_cam.mp4"),
        store_id="store-1",
        camera_id="rest_all_cam",
        zones=[
            {
                "zone_id": "ZONE_001",
                "zone_name": "Lakme Counter",
                "category": "Cosmetics",
                "confidence": 0.91,
                "polygon": [[0, 0], [10, 0], [10, 10]],
            }
        ],
        snapshot_root=tmp_path,
    )

    assert records[0]["ai_name"] == "Lakme Counter"
    assert records[0]["ai_category"] == "Cosmetics"
    assert records[0]["ai_confidence"] == 0.91
