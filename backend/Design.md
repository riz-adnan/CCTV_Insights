# Design

## Plain-Language Architecture Overview

The system turns uploaded CCTV videos into store analytics.

At a high level, the backend has four jobs:

1. Accept store login and video uploads.
2. Run a video pipeline that detects people and produces structured events.
3. Store events, zones, uploads, and POS transactions in MongoDB.
4. Serve analytics APIs for metrics, funnel, heatmap, anomalies, and zone review.

## Main Pieces

### FastAPI Backend

`app/main.py` is the API entry point. It defines routes for authentication,
video upload, event ingestion, zone ingestion, POS loading, zone review, and
analytics.

When a store uploads videos, the API saves them under:

```text
backend/uploads/<store_id>/<upload_date>/<upload_id>
```

The API then starts the video pipeline in a background task. The upload request
can return quickly while processing continues.

### MongoDB

MongoDB stores:

- store accounts
- uploaded video metadata
- event records
- POS transactions
- AI-detected and human-confirmed zones

Indexes are created at startup for store names, event IDs, event lookups, POS
transactions, and zone records.

### Qdrant

Qdrant is connected during startup and included in health checks. It is prepared
for vector/search features, although the current analytics flow mostly uses
MongoDB records.

### Video Pipeline

`app/video_pipeline.py` processes uploaded videos.

For each video:

1. It extracts the first frame.
2. A Vision LLM identifies whether the camera is an entry, billing, or zone camera.
3. The LLM returns an entry line or store-zone polygons.
4. The pipeline saves zone records and snapshots.
5. YOLOv8 detects people.
6. ByteTrack follows each person across frames.
7. The pipeline converts movement into events.
8. Events are saved to `events.jsonl`.
9. Events and zones are posted back to the API if an API URL is provided.

### Analytics

`app/analytics.py` reads stored events and POS transactions to compute:

- unique visitors
- conversion rate
- average dwell time per zone
- current queue depth
- abandonment rate
- funnel counts
- heatmap scores
- anomaly messages

## Event Flow

The core event flow is:

```text
Upload videos
  -> save files
  -> run pipeline
  -> detect people
  -> classify movement and zone activity
  -> create structured events
  -> ingest events through the API
  -> store in MongoDB
  -> serve analytics from stored data
```

Events are append-only records. Each event has a unique ID, store ID, camera ID,
visitor ID, event type, timestamp, confidence score, and optional metadata.

## Zone Review Flow

The Vision LLM can suggest zone names and categories. The backend stores those
suggestions with a status.

The UI or API user can then review zones:

```text
GET /stores/{store_id}/zones/review
```

They can confirm or override the labels:

```text
POST /stores/{store_id}/zones/confirm
```

This keeps AI useful without making it the final authority on store layout.

## AI-Assisted Decisions

### 1. Vision LLM For Layout Detection

An LLM shaped the choice to use the first CCTV frame to infer entry lines,
retail-zone polygons, zone names, categories, brands, and staff uniform colors.

We agreed with the suggestion because store layouts vary, and hard-coding every
camera angle would make the pipeline brittle. The implementation still includes
fallback layouts so the pipeline can run when the LLM is unavailable.

### 2. Event Schema

An LLM suggested using a compact event stream with typed event names and a
metadata object for fields that vary by event type.

We agreed with this design because analytics can depend on stable core fields,
while the pipeline can still attach extra details such as queue depth, zone name,
entry count, crossing direction, brand, category, and staff uniform match.

### 3. API And Pipeline Separation

An LLM suggested not making users wait for video processing inside the upload
request. It recommended separating upload from processing and using ingestion
endpoints as the contract between the pipeline and the API.

We mostly agreed. For this version, the API uses FastAPI background tasks instead
of a full external queue. A queue-based worker would be better for production,
but background tasks keep the local Docker setup smaller and easier to explain.

## Design Tradeoffs

The current design is intentionally simple. It is good for local development,
demo usage, and small upload batches.

For heavier production use, the next architecture step would be:

- move video processing into a dedicated worker service
- add a queue such as Redis Queue, Celery, or Kafka
- store pipeline job status
- make uploads resumable for very large videos
- add authentication tokens instead of store-name/password-only API access
