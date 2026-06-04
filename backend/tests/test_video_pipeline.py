from pathlib import Path

from app.video_pipeline import process_video


class FakeList:
    def __init__(self, values):
        self.values = values

    def tolist(self):
        return self.values

    def int(self):
        return self


class FakeBoxes:
    def __init__(self, boxes, ids, confidences):
        self.xyxy = FakeList(boxes)
        self.id = FakeList(ids)
        self.conf = FakeList(confidences)


class FakeResult:
    def __init__(self, boxes, ids, confidences):
        self.boxes = FakeBoxes(boxes, ids, confidences)
        self.orig_img = None


class FakeModel:
    def __init__(self, frames):
        self.frames = frames

    def track(self, **kwargs):
        return iter(self.frames)


ENTRY_LAYOUT = {
    "camera_type": "entry",
    "entry_line": {
        "name": "Door",
        "points": [[0, 10], [100, 10]],
        "entry_direction": "down",
        "exit_direction": "up",
        "confidence": 0.9,
    },
    "staff_uniform": {"description": None, "colors": [], "confidence": 0.0},
    "zones": [],
}


def test_process_video_counts_simultaneous_people_individually():
    model = FakeModel(
        [
            FakeResult([[0, 0, 10, 8], [20, 0, 30, 8]], [1, 2], [0.9, 0.8]),
            FakeResult([[0, 12, 10, 20], [20, 12, 30, 20]], [1, 2], [0.9, 0.8]),
        ]
    )

    events = process_video(Path("entry_cam.mp4"), "store-1", model, ENTRY_LAYOUT)

    assert [event["event_type"] for event in events] == ["ENTRY", "ENTRY"]
    assert len({event["visitor_id"] for event in events}) == 2


def test_process_video_marks_exit_crossing_as_entry_count():
    model = FakeModel(
        [
            FakeResult([[0, 0, 10, 8]], [1], [0.9]),
            FakeResult([[0, 12, 10, 20]], [1], [0.9]),
            FakeResult([[0, 0, 10, 8]], [1], [0.9]),
        ]
    )

    events = process_video(Path("entry_cam.mp4"), "store-1", model, ENTRY_LAYOUT)

    assert [event["event_type"] for event in events] == ["ENTRY", "EXIT", "REENTRY"]
    assert events[-1]["metadata"]["entry_count"] == 2
    assert events[-1]["metadata"]["source_crossing"] == "exit"
