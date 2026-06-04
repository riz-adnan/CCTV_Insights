from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

from app.main import app


class FakeCursor:
    def __init__(self, documents):
        self.documents = documents

    async def to_list(self, length=None):
        return list(self.documents)


class FakeCollection:
    def __init__(self, unique_key=None):
        self.documents = []
        self.unique_key = unique_key
        self.unique_values = set()

    async def create_index(self, *args, **kwargs):
        return kwargs.get("name", "index")

    async def insert_one(self, document):
        if self.unique_key:
            value = self.unique_key(document)

            if value in self.unique_values:
                raise DuplicateKeyError("duplicate")

            self.unique_values.add(value)

        self.documents.append(document)
        return SimpleNamespace(inserted_id=document.get("_id"))

    async def update_one(self, query, update, upsert=False):
        for document in self.documents:
            if all(document.get(key) == value for key, value in query.items()):
                document.update(update.get("$set", {}))
                return SimpleNamespace(matched_count=1, modified_count=1, upserted_id=None)

        if not upsert:
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=None)

        document = dict(query)
        document.update(update.get("$setOnInsert", {}))
        document.update(update.get("$set", {}))
        self.documents.append(document)
        return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=document.get("_id"))

    async def find_one(self, query):
        for document in self.documents:
            if all(document.get(key) == value for key, value in query.items()):
                return document

        return None

    def find(self, query):
        def matches(document):
            return all(document.get(key) == value for key, value in query.items())

        return FakeCursor([document for document in self.documents if matches(document)])


class FakeMongo:
    def __init__(self):
        self.events = FakeCollection(unique_key=lambda document: document["event_id"])
        self.pos_transactions = FakeCollection(
            unique_key=lambda document: (document["store_id"], document["transaction_id"])
        )
        self.zones = FakeCollection(unique_key=lambda document: (document["store_id"], document["zone_id"]))


def make_client():
    mongo = FakeMongo()
    app.state.databases = SimpleNamespace(
        mongo_db=mongo,
        mongo_status=SimpleNamespace(connected=True, error=None),
        qdrant_status=SimpleNamespace(connected=True, error=None),
        health=lambda: {
            "mongodb": {"connected": True, "error": None},
            "qdrant": {"connected": True, "error": None},
        },
    )
    return TestClient(app), mongo


def event(event_id, visitor_id="visitor-1", event_type="ENTRY", **overrides):
    payload = {
        "event_id": event_id,
        "store_id": "store-1",
        "camera_id": "entry_cam",
        "visitor_id": visitor_id,
        "event_type": event_type,
        "timestamp": "2026-06-02T10:00:00+00:00",
        "zone_id": "entry",
        "dwell_ms": None,
        "is_staff": False,
        "confidence": 0.9,
        "metadata": {"queue_depth": None, "sku_zone": None, "session_seq": 1},
    }
    payload.update(overrides)
    return payload


def test_ingest_valid_events():
    client, mongo = make_client()

    response = client.post("/events/ingest", json={"events": [event("event-1")]})

    assert response.status_code == 200
    assert response.json()["inserted"] == 1
    assert len(mongo.events.documents) == 1


def test_duplicate_event_id_idempotency():
    client, mongo = make_client()

    client.post("/events/ingest", json={"events": [event("event-1")]})
    response = client.post("/events/ingest", json={"events": [event("event-1")]})

    assert response.status_code == 200
    assert response.json()["duplicates"] == 1
    assert len(mongo.events.documents) == 1


def test_malformed_event_partial_success():
    client, mongo = make_client()

    response = client.post(
        "/events/ingest",
        json={"events": [event("event-1"), {"event_id": "bad", "event_type": "NOPE"}]},
    )

    assert response.status_code == 200
    assert response.json()["inserted"] == 1
    assert response.json()["failed"] == 1
    assert len(response.json()["errors"]) == 1
    assert len(mongo.events.documents) == 1


def test_empty_store_metrics():
    client, _ = make_client()

    response = client.get("/stores/missing-store/metrics")

    assert response.status_code == 200
    assert response.json() == {
        "unique_visitors": 0,
        "conversion_rate": 0.0,
        "avg_dwell_per_zone": {},
        "current_queue_depth": 0,
        "abandonment_rate": 0.0,
    }


def test_all_staff_excluded_from_metrics():
    client, _ = make_client()
    client.post(
        "/events/ingest",
        json={"events": [event("event-1", is_staff=True), event("event-2", "visitor-2", "ZONE_DWELL", is_staff=True, dwell_ms=5000, zone_id="aisle-1")]},
    )

    response = client.get("/stores/store-1/metrics")

    assert response.status_code == 200
    assert response.json()["unique_visitors"] == 0
    assert response.json()["avg_dwell_per_zone"] == {}


def test_reentry_not_double_counted_in_funnel():
    client, _ = make_client()
    client.post(
        "/events/ingest",
        json={"events": [event("event-1"), event("event-2", event_type="REENTRY")]},
    )

    response = client.get("/stores/store-1/funnel")

    assert response.status_code == 200
    assert response.json()["entries"] == 1


def test_zero_purchase_conversion_rate():
    client, _ = make_client()
    client.post(
        "/events/ingest",
        json={
            "events": [
                event("event-1"),
                event("event-2", event_type="BILLING_QUEUE_JOIN", camera_id="billing_cam", zone_id="billing"),
            ]
        },
    )

    response = client.get("/stores/store-1/metrics")

    assert response.status_code == 200
    assert response.json()["conversion_rate"] == 0.0


def test_health_endpoint():
    client, mongo = make_client()
    old_timestamp = datetime.now(timezone.utc) - timedelta(minutes=11)
    mongo.events.documents.append(
        event(
            "event-1",
            timestamp=old_timestamp,
        )
    )

    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"]["mongodb"]["connected"] is True
    assert body["last_event_timestamp"]["store-1"] is not None
    assert body["warnings"][0]["type"] == "STALE_FEED"


def zone_record(zone_id="ZONE_001", **overrides):
    payload = {
        "zone_id": zone_id,
        "store_id": "store-1",
        "camera_id": "rest_all_cam_1",
        "snapshot_url": "/zone-snapshots/store-1/ZONE_001.jpg",
        "ai_name": "Lakme Counter",
        "ai_category": "Beauty & Cosmetics",
        "ai_confidence": 0.91,
        "ai_reasoning": "Brand signage and cosmetic display racks detected.",
        "final_name": None,
        "final_category": None,
        "status": "PENDING_REVIEW",
        "created_at": "2026-06-02T10:00:00+00:00",
        "updated_at": "2026-06-02T10:00:00+00:00",
    }
    payload.update(overrides)
    return payload


def test_zone_review_and_accept_workflow():
    client, mongo = make_client()
    response = client.post("/zones/ingest", json={"zones": [zone_record()]})

    assert response.status_code == 200
    assert response.json()["upserted"] == 1

    review = client.get("/stores/store-1/zones/review")
    assert review.status_code == 200
    assert review.json()[0]["effective_name"] == "Lakme Counter"

    confirmed = client.post(
        "/stores/store-1/zones/confirm",
        json=[{"zone_id": "ZONE_001", "final_name": "Lakme Counter", "final_category": "Beauty & Cosmetics"}],
    )

    assert confirmed.status_code == 200
    assert confirmed.json()[0]["status"] == "APPROVED"
    assert mongo.zones.documents[0]["final_name"] == "Lakme Counter"


def test_zone_confirm_override_sets_overridden_status():
    client, _ = make_client()
    client.post("/zones/ingest", json={"zones": [zone_record()]})

    response = client.post(
        "/stores/store-1/zones/confirm",
        json=[{"zone_id": "ZONE_001", "final_name": "Cosmetics Wall", "final_category": "Cosmetics"}],
    )

    assert response.status_code == 200
    assert response.json()[0]["status"] == "OVERRIDDEN"
    assert response.json()[0]["effective_name"] == "Cosmetics Wall"
