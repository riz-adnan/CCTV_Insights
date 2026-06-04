from contextlib import asynccontextmanager
import csv
import logging
from datetime import date, datetime, timezone
from io import StringIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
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
    ZoneConfirmation,
    ZoneIngestResponse,
    ZoneRecord,
    ZoneReviewItem,
)
from app.security import hash_password, verify_password
from app.services.pos_importer import POSImportError, parse_pos_file, save_transactions
from app.video_pipeline import process_upload

UPLOAD_DIR = Path(__file__).resolve().parent.parent / "uploads"
ZONE_SNAPSHOT_DIR = UPLOAD_DIR / "zones"
MAX_FILE_SIZE = 250 * 1024 * 1024
logger = logging.getLogger(__name__)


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
ZONE_SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/zone-snapshots", StaticFiles(directory=ZONE_SNAPSHOT_DIR), name="zone-snapshots")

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


async def fetch_store_zones(databases: DatabaseClients, store_id: str) -> list[dict[str, Any]]:
    return await databases.mongo_db.zones.find({"store_id": store_id}).to_list(length=None)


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


@app.post("/zones/ingest", response_model=ZoneIngestResponse)
async def ingest_zones(request: Request) -> ZoneIngestResponse:
    databases = get_databases(request)
    upserted = 0
    failed = 0
    errors: list[dict[str, Any]] = []

    try:
        payload = await request.json()
    except Exception as exc:
        return ZoneIngestResponse(upserted=0, failed=1, errors=[{"index": None, "error": f"Invalid JSON payload: {exc}"}])

    zones_payload = payload.get("zones") if isinstance(payload, dict) else payload
    if not isinstance(zones_payload, list):
        return ZoneIngestResponse(upserted=0, failed=1, errors=[{"index": None, "error": "Payload must contain a zones list."}])

    for index, raw_zone in enumerate(zones_payload):
        try:
            zone = ZoneRecord.model_validate(raw_zone)
        except ValidationError as exc:
            failed += 1
            errors.append({"index": index, "zone_id": raw_zone.get("zone_id") if isinstance(raw_zone, dict) else None, "error": validation_errors(exc)})
            continue

        document = zone.to_mongo()
        try:
            await databases.mongo_db.zones.update_one(
                {"store_id": zone.store_id, "zone_id": zone.zone_id},
                {
                    "$set": {
                        "camera_id": document.get("camera_id"),
                        "snapshot_url": document["snapshot_url"],
                        "ai_name": document["ai_name"],
                        "ai_category": document["ai_category"],
                        "ai_confidence": document["ai_confidence"],
                        "ai_reasoning": document.get("ai_reasoning"),
                        "updated_at": document["updated_at"],
                    },
                    "$setOnInsert": {
                        "zone_id": document["zone_id"],
                        "store_id": document["store_id"],
                        "final_name": None,
                        "final_category": None,
                        "status": document["status"],
                        "created_at": document["created_at"],
                    },
                },
                upsert=True,
            )
            upserted += 1
        except Exception as exc:
            failed += 1
            errors.append({"index": index, "zone_id": zone.zone_id, "error": str(exc)})

    return ZoneIngestResponse(upserted=upserted, failed=failed, errors=errors)


def zone_review_item(zone: dict[str, Any]) -> ZoneReviewItem:
    effective_name = zone.get("final_name") or zone.get("ai_name")
    effective_category = zone.get("final_category") or zone.get("ai_category")
    return ZoneReviewItem(
        zone_id=zone["zone_id"],
        snapshot_url=zone["snapshot_url"],
        ai_name=zone["ai_name"],
        ai_category=zone["ai_category"],
        ai_confidence=zone["ai_confidence"],
        ai_reasoning=zone.get("ai_reasoning"),
        final_name=zone.get("final_name"),
        final_category=zone.get("final_category"),
        status=zone.get("status", "PENDING_REVIEW"),
        effective_name=effective_name,
        effective_category=effective_category,
    )


@app.get("/stores/{store_id}/zones/review", response_model=list[ZoneReviewItem])
async def review_store_zones(store_id: str, request: Request) -> list[ZoneReviewItem]:
    databases = get_databases(request)
    zones = await fetch_store_zones(databases, store_id)
    zones.sort(key=lambda zone: (zone.get("camera_id") or "", zone.get("zone_id") or ""))
    return [zone_review_item(zone) for zone in zones]


@app.post("/stores/{store_id}/zones/confirm", response_model=list[ZoneReviewItem])
async def confirm_store_zones(store_id: str, confirmations: list[ZoneConfirmation], request: Request) -> list[ZoneReviewItem]:
    databases = get_databases(request)
    now = datetime.now(timezone.utc)

    for confirmation in confirmations:
        zone = await databases.mongo_db.zones.find_one({"store_id": store_id, "zone_id": confirmation.zone_id})
        if not zone:
            raise HTTPException(status_code=404, detail=f"Zone {confirmation.zone_id} was not found.")

        status = (
            "APPROVED"
            if confirmation.final_name == zone.get("ai_name") and confirmation.final_category == zone.get("ai_category")
            else "OVERRIDDEN"
        )
        await databases.mongo_db.zones.update_one(
            {"store_id": store_id, "zone_id": confirmation.zone_id},
            {
                "$set": {
                    "final_name": confirmation.final_name,
                    "final_category": confirmation.final_category,
                    "status": status,
                    "updated_at": now,
                }
            },
        )

    zones = await fetch_store_zones(databases, store_id)
    zones.sort(key=lambda zone: (zone.get("camera_id") or "", zone.get("zone_id") or ""))
    return [zone_review_item(zone) for zone in zones]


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
    zones = await fetch_store_zones(databases, store_id)
    return [HeatmapZone(**zone) for zone in heatmap_for_store(events, zones)]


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


async def save_upload_file(
    *,
    prefix: str,
    file: UploadFile,
    destination_dir: Path,
) -> Path:
    if not file.filename:
        raise HTTPException(status_code=400, detail=f"{prefix} file name is required.")

    safe_name = Path(file.filename).name
    stored_name = f"{prefix}_{uuid4().hex}_{safe_name}"
    destination = destination_dir / stored_name
    total_size = 0

    try:
        with destination.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                total_size += len(chunk)

                if total_size > MAX_FILE_SIZE:
                    output.close()
                    destination.unlink(missing_ok=True)
                    raise HTTPException(status_code=413, detail=f"{prefix} file is larger than 250 MB.")

                output.write(chunk)
    finally:
        await file.close()

    return destination


async def import_optional_pos_file(
    *,
    databases: DatabaseClients,
    pos_file: UploadFile | None,
    destination_dir: Path,
    store_id: str,
) -> tuple[bool, int, list[str], str | None]:
    if pos_file is None or not pos_file.filename:
        return False, 0, [], None

    warnings: list[str] = []
    pos_path = await save_upload_file(prefix="pos", file=pos_file, destination_dir=destination_dir)

    try:
        transactions = parse_pos_file(pos_path, store_id)
        result = await save_transactions(databases.mongo_db.pos_transactions, transactions)
        if result["failed"]:
            warnings.append(f"{result['failed']} POS transactions could not be saved.")
        return True, result["inserted"], warnings, pos_path.name
    except POSImportError as exc:
        return True, 0, [f"POS file uploaded but could not be parsed because {exc}"], pos_path.name
    except Exception as exc:
        logger.exception("POS import failed for %s", pos_path)
        return True, 0, [f"POS file uploaded but could not be parsed because {exc}"], pos_path.name


def process_upload_background(upload_dir: Path, store_id: str, api_url: str) -> None:
    try:
        logger.info("Starting CCTV video pipeline for %s", upload_dir)
        process_upload(upload_dir, store_id, api_url)
    except Exception:
        logger.exception("CCTV video pipeline failed for %s", upload_dir)


@app.post("/upload", response_model=UploadResponse)
async def upload_store_videos(
    request: Request,
    background_tasks: BackgroundTasks,
    store_id: str = Form(...),
    upload_date: date = Form(...),
    entry_cam: UploadFile | None = File(default=None),
    billing_cam: UploadFile | None = File(default=None),
    rest_all_cam: list[UploadFile] | None = File(default=None),
    entry_video: UploadFile | None = File(default=None),
    billing_video: UploadFile | None = File(default=None),
    other_videos: list[UploadFile] | None = File(default=None),
    pos_file: UploadFile | None = File(default=None),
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

    entry_upload = entry_cam or entry_video
    billing_upload = billing_cam or billing_video
    rest_uploads = rest_all_cam or other_videos or []

    if entry_upload is None:
        raise HTTPException(status_code=400, detail="Entry camera video is required.")

    if billing_upload is None:
        raise HTTPException(status_code=400, detail="Billing camera video is required.")

    if not rest_uploads:
        raise HTTPException(status_code=400, detail="At least one rest all cam video is required.")

    videos = [
        await save_camera_file(camera="entry_cam", file=entry_upload, destination_dir=destination_dir),
        await save_camera_file(camera="billing_cam", file=billing_upload, destination_dir=destination_dir),
    ]
    videos.extend(
        [
            await save_camera_file(camera="rest_all_cam", file=file, destination_dir=destination_dir)
            for file in rest_uploads
        ]
    )
    pos_file_uploaded, transactions_loaded, warnings, stored_pos_file = await import_optional_pos_file(
        databases=databases,
        pos_file=pos_file,
        destination_dir=destination_dir,
        store_id=store_id,
    )

    upload_doc = {
        "_id": upload_id,
        "store_id": store_object_id,
        "store_name": store["store_name"],
        "upload_date": upload_date_text,
        "videos": [video.model_dump() for video in videos],
        "pos_file": stored_pos_file,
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

    api_url = str(request.base_url).rstrip("/")
    background_tasks.add_task(process_upload_background, destination_dir, store_id, api_url)

    response_status = "success_with_warnings" if warnings else "success"
    if pos_file_uploaded and not warnings:
        message = "Videos uploaded and POS transactions loaded successfully"
    elif pos_file_uploaded:
        message = "Videos uploaded successfully with POS import warnings."
    else:
        message = "Videos uploaded successfully. No POS file provided."

    return UploadResponse(
        upload_id=str(upload_id),
        store_id=store_id,
        upload_date=upload_date_text,
        videos=videos,
        status=response_status,
        videos_uploaded=len(videos),
        pos_file_uploaded=pos_file_uploaded,
        transactions_loaded=transactions_loaded,
        warnings=warnings,
        message=message,
    )
