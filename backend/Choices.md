# Choices

This document records three design decisions, the options considered, what AI
suggested, and what was chosen.

## 1. Detection Model

### Options Considered

- YOLOv8 with ByteTrack
- YOLOv5 with a custom tracker
- Faster R-CNN
- Cloud-only video analysis API

### What AI Suggested

AI suggested using a modern real-time detector with a proven multi-object
tracker instead of building person detection from scratch. It specifically
favored YOLO-style models for CCTV because they are fast, easy to run locally,
and already supported by mature Python tooling.

### What We Chose

We chose YOLOv8 through `ultralytics`, with ByteTrack for tracking.

### Why

YOLOv8 is a practical fit for this project because the pipeline needs to process
uploaded videos without a large training setup. The code only needs person
detections, so the pipeline runs YOLO with `classes=[0]`. ByteTrack provides
stable IDs across frames, which is necessary for dwell time, zone entry/exit,
queue joins, and re-entry logic.

This choice also keeps the system portable. It can run from the command line,
inside the API background task, or in Docker with the same event output.

## 2. Event Schema Design

### Options Considered

- Store raw detections only and compute analytics later.
- Store one wide table with every possible field as a top-level column.
- Store normalized event records with a typed event and flexible metadata.
- Store separate collections for every event type.

### What AI Suggested

AI suggested an append-only event stream with stable IDs, timestamps, camera IDs,
visitor IDs, event types, and a metadata object for event-specific fields.

### What We Chose

We chose a structured `StoreEvent` schema with:

- `event_id`
- `store_id`
- `camera_id`
- `visitor_id`
- `event_type`
- timezone-aware `timestamp`
- optional `zone_id`
- optional `dwell_ms`
- `is_staff`
- detection `confidence`
- typed `metadata`

### Why

The event stream is simple to ingest and easy to replay for analytics. Required
fields make every event traceable to a store, camera, visitor, and time. The
`event_type` enum keeps analytics code predictable, while `metadata` keeps the
schema flexible for fields that only apply to some events, such as queue depth,
entry count, crossing direction, zone name, brand, category, and Vision LLM
confidence.

The API also enforces unique `event_id` values, so rerunning a pipeline can
report duplicates instead of silently double-counting events.

## 3. API Architecture Choice

### Options Considered

- A single script that processes videos and writes files only.
- A synchronous API endpoint that waits for video processing to finish.
- A FastAPI backend that saves uploads, starts processing in a background task,
  and exposes analytics endpoints.
- A queue-based worker architecture with a separate worker service.

### What AI Suggested

AI suggested separating upload/ingestion from analytics and avoiding long-running
video work directly in the request-response path. It also suggested that a full
message queue would be useful later, but might be more infrastructure than this
stage needs.

### What We Chose

We chose FastAPI with:

- upload and auth endpoints
- MongoDB for persistent store, event, zone, POS, and upload records
- Qdrant client wiring for vector/search expansion
- background task execution for the video pipeline
- separate ingestion endpoints for events and zones

### Why

This keeps the API usable immediately after upload while still allowing the
pipeline to post results back into the same validated ingestion contract. It is
simple enough for local Docker development and clear enough to extend later.

A separate worker queue would be more robust for production workloads, but the
current background task design is the right size for this project because it
keeps the deployment small and the pipeline easy to run manually.
