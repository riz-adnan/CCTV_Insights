from contextlib import asynccontextmanager
import csv
from datetime import date, datetime, timezone
from io import StringIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from app.analytics import (
    anomalies_for_store,
    funnel_for_store,
    heatmap_for_store,
    metrics_for_store,
    stale_feed_warnings,
)
from app.config import get_settings
from app.database import DatabaseClients
from app.models import (
    Anomaly,
    AuthResponse,
    EventIngestResponse,
    FunnelResponse,
    HeatmapZone,
    MetricsResponse,
    StoreCredentials,
    StoreEvent,
    StorePublic,
    UploadResponse,
    UploadedVideo,
)
from app.security import hash_password, verify_password

UPLOAD_DIR = Path(__file__).resolve().parent.parent / "uploads"
MAX_FILE_SIZE = 250 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.databases = DatabaseClients(settings)
    await app.state.databases.connect()

    try:
        yield
    finally:
        await app.state.databases.close()


app = FastAPI(title="CCTV Upload API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def fetch_store_events(databases: DatabaseClients, store_id: str) -> list[dict[str, Any]]:
    return await databases.mongo_db.events.find({"store_id": store_id}).to_list(length=None)


async def fetch_store_transactions(databases: DatabaseClients, store_id: str) -> list[dict[str, Any]]:
    return await databases.mongo_db.pos_transactions.find({"store_id": store_id}).to_list(length=None)


def validation_errors(exc: ValidationError) -> list[dict[str, Any]]:
    return [
        {
            "loc": list(error.get("loc", [])),
            "msg": error.get("msg", "Invalid value"),
            "type": error.get("type", "value_error"),
        }
        for error in exc.errors()
    ]


@app.get("/health")
async def health_check(request: Request) -> dict[str, Any]:
    databases: DatabaseClients = request.app.state.databases
    last_event_timestamp: dict[str, datetime] = {}
    warnings: list[dict[str, str]] = []

    if databases.mongo_db is not None:
        events = await databases.mongo_db.events.find({}).to_list(length=None)

        for event in events:
            store_id = event.get("store_id")
            timestamp = event.get("timestamp")

            if not store_id or timestamp is None:
                continue

            if store_id not in last_event_timestamp or timestamp > last_event_timestamp[store_id]:
                last_event_timestamp[store_id] = timestamp

        warnings = stale_feed_warnings(last_event_timestamp)

    return {
        "status": "ok" if databases.mongo_status.connected else "degraded",
        "database": databases.health(),
        "last_event_timestamp": last_event_timestamp,
        "warnings": warnings,
    }


def get_databases(request: Request) -> DatabaseClients:
    databases: DatabaseClients = request.app.state.databases

    if databases.mongo_db is None:
        raise HTTPException(status_code=503, detail="MongoDB is not connected.")

    return databases


def normalize_store_name(store_name: str) -> str:
    return " ".join(store_name.strip().lower().split())


def store_response(store: dict, message: str) -> AuthResponse:
    return AuthResponse(
        message=message,
        store=StorePublic(
            id=str(store["_id"]),
            store_name=store["store_name"],
            created_at=store["created_at"],
        ),
    )


@app.post("/events/ingest", response_model=EventIngestResponse)
async def ingest_events(request: Request) -> EventIngestResponse:
    databases = get_databases(request)
    inserted = 0
    duplicates = 0
    failed = 0
    errors: list[dict[str, Any]] = []

    try:
        payload = await request.json()
    except Exception as exc:
        return EventIngestResponse(
            inserted=0,
            duplicates=0,
            failed=1,
            errors=[{"index": None, "error": f"Invalid JSON payload: {exc}"}],
        )

    events_payload = payload.get("events") if isinstance(payload, dict) else payload

    if not isinstance(events_payload, list):
        return EventIngestResponse(
            inserted=0,
            duplicates=0,
            failed=1,
            errors=[{"index": None, "error": "Payload must be a list of events or an object with an events list."}],
        )

    for index, raw_event in enumerate(events_payload):
        try:
            event = StoreEvent.model_validate(raw_event)
        except ValidationError as exc:
            failed += 1
            errors.append(
                {
                    "index": index,
                    "event_id": raw_event.get("event_id") if isinstance(raw_event, dict) else None,
                    "error": validation_errors(exc),
                }
            )
            continue
        except Exception as exc:
            failed += 1
            errors.append({"index": index, "event_id": None, "error": str(exc)})
            continue

        try:
            await databases.mongo_db.events.insert_one(event.to_mongo())
            inserted += 1
        except DuplicateKeyError:
            duplicates += 1
        except Exception as exc:
            failed += 1
            errors.append({"index": index, "event_id": event.event_id, "error": str(exc)})

    return EventIngestResponse(inserted=inserted, duplicates=duplicates, failed=failed, errors=errors)


def parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        return parsed.replace(tzinfo=timezone.utc)

    return parsed


@app.post("/pos/load")
async def load_pos_csv(
    request: Request,
    store_id: str = Form(...),
    csv_file: UploadFile = File(...),
) -> dict[str, Any]:
    databases = get_databases(request)
    content = (await csv_file.read()).decode("utf-8-sig")
    reader = csv.DictReader(StringIO(content))
    inserted = 0
    duplicates = 0
    failed = 0
    errors: list[dict[str, Any]] = []

    for index, row in enumerate(reader, start=1):
        transaction_id = row.get("transaction_id") or row.get("order_id")

        try:
            if not transaction_id:
                raise ValueError("transaction_id or order_id is required")

            document = {
                "store_id": store_id,
                "transaction_id": transaction_id,
                "order_id": row.get("order_id"),
                "timestamp": parse_timestamp(row["timestamp"]),
                "amount": float(row["amount"]),
            }
        except Exception as exc:
            failed += 1
            errors.append({"row": index, "error": str(exc)})
            continue

        try:
            await databases.mongo_db.pos_transactions.insert_one(document)
            inserted += 1
        except DuplicateKeyError:
            duplicates += 1
        except Exception as exc:
            failed += 1
            errors.append({"row": index, "transaction_id": transaction_id, "error": str(exc)})

    await csv_file.close()
    return {"inserted": inserted, "duplicates": duplicates, "failed": failed, "errors": errors}


@app.get("/stores/{store_id}/metrics", response_model=MetricsResponse)
async def get_store_metrics(store_id: str, request: Request) -> MetricsResponse:
    databases = get_databases(request)
    events = await fetch_store_events(databases, store_id)
    transactions = await fetch_store_transactions(databases, store_id)
    return MetricsResponse(**metrics_for_store(events, transactions))


@app.get("/stores/{store_id}/funnel", response_model=FunnelResponse)
async def get_store_funnel(store_id: str, request: Request) -> FunnelResponse:
    databases = get_databases(request)
    events = await fetch_store_events(databases, store_id)
    transactions = await fetch_store_transactions(databases, store_id)
    return FunnelResponse(**funnel_for_store(events, transactions))


@app.get("/stores/{store_id}/heatmap", response_model=list[HeatmapZone])
async def get_store_heatmap(store_id: str, request: Request) -> list[HeatmapZone]:
    databases = get_databases(request)
    events = await fetch_store_events(databases, store_id)
    return [HeatmapZone(**zone) for zone in heatmap_for_store(events)]


@app.get("/stores/{store_id}/anomalies", response_model=list[Anomaly])
async def get_store_anomalies(store_id: str, request: Request) -> list[Anomaly]:
    databases = get_databases(request)
    events = await fetch_store_events(databases, store_id)
    transactions = await fetch_store_transactions(databases, store_id)
    return [Anomaly(**anomaly) for anomaly in anomalies_for_store(events, transactions)]


@app.post("/auth/signup", response_model=AuthResponse, status_code=201)
async def signup(credentials: StoreCredentials, request: Request) -> AuthResponse:
    databases = get_databases(request)
    store_name = credentials.store_name.strip()
    normalized_name = normalize_store_name(store_name)

    if not normalized_name:
        raise HTTPException(status_code=400, detail="Store name is required.")

    now = datetime.now(timezone.utc)
    store = {
        "store_name": store_name,
        "store_name_normalized": normalized_name,
        "password_hash": hash_password(credentials.password),
        "created_at": now,
        "updated_at": now,
    }

    try:
        result = await databases.mongo_db.stores.insert_one(store)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Store name already exists.") from None

    store["_id"] = result.inserted_id
    return store_response(store, "Signup successful.")


@app.post("/auth/login", response_model=AuthResponse)
async def login(credentials: StoreCredentials, request: Request) -> AuthResponse:
    databases = get_databases(request)
    normalized_name = normalize_store_name(credentials.store_name)

    store = await databases.mongo_db.stores.find_one({"store_name_normalized": normalized_name})

    if not store or not verify_password(credentials.password, store.get("password_hash", "")):
        raise HTTPException(status_code=401, detail="Invalid store name or password.")

    return store_response(store, "Login successful.")


async def save_camera_file(
    *,
    camera: str,
    file: UploadFile,
    destination_dir: Path,
) -> UploadedVideo:
    if not file.filename:
        raise HTTPException(status_code=400, detail=f"{camera} file name is required.")

    safe_name = Path(file.filename).name
    stored_name = f"{camera}_{uuid4().hex}_{safe_name}"
    destination = destination_dir / stored_name

    total_size = 0

    try:
        with destination.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                total_size += len(chunk)

                if total_size > MAX_FILE_SIZE:
                    output.close()
                    destination.unlink(missing_ok=True)
                    raise HTTPException(status_code=413, detail=f"{camera} file is larger than 250 MB.")

                output.write(chunk)
    finally:
        await file.close()

    return UploadedVideo(
        camera=camera,
        filename=safe_name,
        stored_filename=stored_name,
        content_type=file.content_type or "application/octet-stream",
        size=total_size,
    )


@app.post("/upload", response_model=UploadResponse)
async def upload_store_videos(
    request: Request,
    store_id: str = Form(...),
    upload_date: date = Form(...),
    entry_cam: UploadFile = File(...),
    billing_cam: UploadFile = File(...),
    rest_all_cam: list[UploadFile] = File(...),
) -> UploadResponse:
    databases = get_databases(request)

    try:
        store_object_id = ObjectId(store_id)
    except InvalidId:
        raise HTTPException(status_code=400, detail="Invalid store id.") from None

    store = await databases.mongo_db.stores.find_one({"_id": store_object_id})

    if not store:
        raise HTTPException(status_code=404, detail="Store not found.")

    upload_id = ObjectId()
    upload_date_text = upload_date.isoformat()
    destination_dir = UPLOAD_DIR / store_id / upload_date_text / str(upload_id)
    destination_dir.mkdir(parents=True, exist_ok=True)

    if not rest_all_cam:
        raise HTTPException(status_code=400, detail="At least one rest all cam video is required.")

    videos = [
        await save_camera_file(camera="entry_cam", file=entry_cam, destination_dir=destination_dir),
        await save_camera_file(camera="billing_cam", file=billing_cam, destination_dir=destination_dir),
    ]
    videos.extend(
        [
            await save_camera_file(camera="rest_all_cam", file=file, destination_dir=destination_dir)
            for file in rest_all_cam
        ]
    )

    upload_doc = {
        "_id": upload_id,
        "store_id": store_object_id,
        "store_name": store["store_name"],
        "upload_date": upload_date_text,
        "videos": [video.model_dump() for video in videos],
        "created_at": datetime.now(timezone.utc),
    }

    await databases.mongo_db.store_uploads.insert_one(upload_doc)
    await databases.mongo_db.stores.update_one(
        {"_id": store_object_id},
        {
            "$push": {"upload_ids": upload_id},
            "$set": {"updated_at": datetime.now(timezone.utc)},
        },
    )

    return UploadResponse(
        upload_id=str(upload_id),
        store_id=store_id,
        upload_date=upload_date_text,
        videos=videos,
        message="Videos uploaded successfully.",
    )
