# CCTV Backend

FastAPI backend for uploading retail CCTV videos, running a people-tracking
pipeline, storing structured events, and serving store analytics.

## What It Does

- Creates store accounts with `POST /auth/signup` and `POST /auth/login`.
- Accepts entry, billing, rest-of-store, and optional POS files with `POST /upload`.
- Runs the CCTV pipeline after upload, or manually from the command line.
- Detects people with YOLOv8 and tracks them with ByteTrack.
- Uses a Vision LLM on the first frame to identify entry lines, retail zones, and staff uniform colors.
- Stores events, zones, uploads, stores, and POS transactions in MongoDB.
- Serves metrics, funnel, heatmap, anomaly, and zone-review APIs.

## Requirements

- Docker Desktop
- MongoDB connection string, either local MongoDB or MongoDB Atlas
- Optional but recommended: Gemini or OpenAI API key for Vision LLM layout detection
- Python 3.11+ if running the pipeline or tests outside Docker

## Environment Setup

From the project root:

```powershell
Copy-Item backend\.env.example backend\.env
```

Edit `backend/.env`:

```env
MONGODB_URI=mongodb+srv://<username>:<password>@<cluster-host>/
MONGODB_DATABASE=cctv
QDRANT_URL=http://qdrant:6333
QDRANT_API_KEY=
QDRANT_TIMEOUT=5
VISION_LLM_PROVIDER=gemini
VISION_MODEL_NAME=gemini-1.5-flash
OPENAI_API_KEY=
GEMINI_API_KEY=<your-key-if-using-gemini>
```

Use `QDRANT_URL=http://qdrant:6333` when running through Docker Compose because
the backend talks to the Qdrant service by container name. Use
`QDRANT_URL=http://localhost:6333` when running the backend directly on your
machine.

The Compose file starts the backend and Qdrant. It does not start MongoDB, so
`MONGODB_URI` must point to a reachable MongoDB instance.

## Run With Docker

From the project root:

```powershell
docker compose up --build
```

The API will be available at:

```text
http://localhost:8000
```

Check health:

```powershell
Invoke-RestMethod http://localhost:8000/health
```

Interactive API docs:

```text
http://localhost:8000/docs
```

Uploaded files are stored on your machine in:

```text
backend/uploads
```

## Run The API Step By Step

### 1. Start The API

```powershell
docker compose up --build
```

### 2. Create A Store

```powershell
$signup = Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:8000/auth/signup `
  -ContentType "application/json" `
  -Body '{"store_name":"Demo Store","password":"demo-password"}'

$storeId = $signup.store.id
$storeId
```

If the store already exists, log in instead:

```powershell
$login = Invoke-RestMethod `
  -Method Post `
  -Uri http://localhost:8000/auth/login `
  -ContentType "application/json" `
  -Body '{"store_name":"Demo Store","password":"demo-password"}'

$storeId = $login.store.id
```

### 3. Upload CCTV Videos

The upload endpoint requires:

- `store_id`
- `upload_date`
- one entry camera video
- one billing camera video
- at least one rest-of-store video
- optional POS CSV file

```powershell
curl.exe -X POST http://localhost:8000/upload `
  -F "store_id=$storeId" `
  -F "upload_date=2026-06-04" `
  -F "entry_cam=@C:\path\to\entry.mp4" `
  -F "billing_cam=@C:\path\to\billing.mp4" `
  -F "rest_all_cam=@C:\path\to\store-floor.mp4" `
  -F "pos_file=@C:\path\to\pos.csv"
```

The API saves the files under:

```text
backend/uploads/<store_id>/<upload_date>/<upload_id>
```

After saving the files, the API starts the video pipeline as a background task.
The pipeline writes `events.jsonl` in the upload folder and posts detected
events back to `POST /events/ingest`.

### 4. Review AI-Detected Zones

```powershell
Invoke-RestMethod "http://localhost:8000/stores/$storeId/zones/review"
```

Confirm or override zone labels:

```powershell
Invoke-RestMethod `
  -Method Post `
  -Uri "http://localhost:8000/stores/$storeId/zones/confirm" `
  -ContentType "application/json" `
  -Body '[{"zone_id":"billing","final_name":"Billing Counter","final_category":"Checkout"}]'
```

### 5. Read Analytics

```powershell
Invoke-RestMethod "http://localhost:8000/stores/$storeId/metrics"
Invoke-RestMethod "http://localhost:8000/stores/$storeId/funnel"
Invoke-RestMethod "http://localhost:8000/stores/$storeId/heatmap"
Invoke-RestMethod "http://localhost:8000/stores/$storeId/anomalies"
```

## Run The Pipeline Manually

Use this when videos are already in an upload folder and you want to rerun
processing without uploading again.

### 1. Create A Python Environment

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Make Sure The API Is Running

The manual pipeline can post events and zones back into the API:

```powershell
docker compose up --build
```

### 3. Locate An Upload Folder

Upload folders look like this:

```text
backend/uploads/<store_id>/<upload_date>/<upload_id>
```

Each folder should contain videos whose names start with:

- `entry_cam`
- `billing_cam`
- `rest_all_cam`

### 4. Run The Pipeline

From `backend`:

```powershell
python -m app.video_pipeline `
  .\uploads\<store_id>\<upload_date>\<upload_id> `
  --store-id <store_id> `
  --api-url http://localhost:8000
```

What happens:

1. The first frame is extracted from each video.
2. A Vision LLM identifies camera type, entry line, store zones, and staff uniform colors.
3. If the LLM is unavailable, the pipeline falls back to simple whole-frame zones.
4. YOLOv8 detects people in each frame.
5. ByteTrack keeps stable track IDs across frames.
6. The pipeline emits events such as `ENTRY`, `REENTRY`, `ZONE_ENTER`, `ZONE_DWELL`, `ZONE_EXIT`, and `BILLING_QUEUE_JOIN`.
7. Events are written to `events.jsonl`.
8. If `--api-url` is provided, events are posted to `POST /events/ingest` and zones are posted to `POST /zones/ingest`.

## Event Ingestion Format

`POST /events/ingest` accepts either a list of events or an object with an
`events` list:

```json
{
  "events": [
    {
      "event_id": "event-001",
      "store_id": "store-id",
      "camera_id": "entry_cam",
      "visitor_id": "store-id:person:abc",
      "event_type": "ENTRY",
      "timestamp": "2026-06-04T10:00:00+00:00",
      "zone_id": "entry",
      "dwell_ms": null,
      "is_staff": false,
      "confidence": 0.91,
      "metadata": {
        "queue_depth": null,
        "sku_zone": null,
        "session_seq": 1,
        "entry_count": 1,
        "crossing_direction": "entry",
        "source_crossing": "entry",
        "brand": null,
        "category": null,
        "zone_name": "Main Entrance",
        "vision_confidence": 0.82,
        "appearance_distance": null,
        "staff_uniform_match": null
      }
    }
  ]
}
```

Timestamps must include timezone information.

## POS CSV Format

POS files can be uploaded with `POST /upload` as `pos_file` or loaded directly
with `POST /pos/load`.

Expected columns:

```csv
transaction_id,order_id,timestamp,amount
txn-001,order-001,2026-06-04T10:15:00+00:00,250.00
```

`transaction_id` or `order_id` is required. `timestamp` and `amount` are
required.

## Run Without Docker

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Set `MONGODB_URI` and `QDRANT_URL` in `backend/.env` before starting.

## Tests

```powershell
cd backend
pip install -r requirements-dev.txt
pytest
```

## Main Endpoints

- `GET /health`
- `POST /auth/signup`
- `POST /auth/login`
- `POST /upload`
- `POST /events/ingest`
- `POST /zones/ingest`
- `GET /stores/{store_id}/zones/review`
- `POST /stores/{store_id}/zones/confirm`
- `POST /pos/load`
- `GET /stores/{store_id}/metrics`
- `GET /stores/{store_id}/funnel`
- `GET /stores/{store_id}/heatmap`
- `GET /stores/{store_id}/anomalies`
