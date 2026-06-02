# FastAPI Backend

## Setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Run

```powershell
uvicorn app.main:app --reload --port 8000
```

## Run With Docker

From the project root:

```powershell
docker compose up --build
```

The compose stack starts the backend on `http://localhost:8000`, MongoDB on
`localhost:27017`, and Qdrant on `localhost:6333`. Uploaded files are persisted
to `backend/uploads` on your machine.

## Tests

```powershell
cd backend
pip install -r requirements-dev.txt
pytest
```

## Event Ingestion

```powershell
python -m app.video_pipeline .\uploads\<store_id>\<date>\<upload_id> --store-id <store_id> --api-url http://localhost:8000
```

The video pipeline uses YOLOv8 with ByteTrack through `ultralytics`. Install it
in the backend environment before running the pipeline:

```powershell
pip install ultralytics
```

## Environment

Copy `.env.example` to `.env` and update the values if your services are not
running on the defaults.

```powershell
Copy-Item .env.example .env
```

## Endpoints

- `GET /health`
- `POST /auth/signup` with JSON body `{ "store_name": "...", "password": "..." }`
- `POST /auth/login` with JSON body `{ "store_name": "...", "password": "..." }`
- `POST /upload` with multipart form fields `store_id`, `upload_date`, `entry_cam`, `billing_cam`, and one or more `rest_all_cam` files
