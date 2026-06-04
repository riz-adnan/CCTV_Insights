from app.vision_layout import line_crossed, parse_layout_response, point_in_polygon


def test_parse_layout_response_normalizes_zone_polygon():
    layout = parse_layout_response(
        {
            "camera_type": "zone",
            "entry_line": None,
            "zones": [
                {
                    "zone_id": "lakme_counter",
                    "zone_name": "Lakme Counter",
                    "brand": "Lakme",
                    "category": "Cosmetics",
                    "polygon": [[0, 0], [10, 0], [10, 10], [0, 10]],
                    "confidence": 0.86,
                }
            ],
        }
    )

    assert layout["zones"][0]["zone_id"] == "lakme_counter"
    assert layout["zones"][0]["polygon"][0] == [0.0, 0.0]


def test_point_in_polygon_detects_inside_and_outside_points():
    polygon = [[0, 0], [10, 0], [10, 10], [0, 10]]

    assert point_in_polygon((5, 5), polygon) is True
    assert point_in_polygon((15, 5), polygon) is False


def test_line_crossed_uses_configured_direction():
    line = {
        "points": [[0, 5], [10, 5]],
        "entry_direction": "down",
        "exit_direction": "up",
    }

    assert line_crossed((5, 4), (5, 6), line) == "entry"
    assert line_crossed((5, 6), (5, 4), line) == "exit"
    assert line_crossed((20, 5), (30, 5), line) is None
