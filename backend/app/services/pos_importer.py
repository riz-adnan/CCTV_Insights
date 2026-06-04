from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pymongo.errors import DuplicateKeyError


TRANSACTION_ID_COLUMNS = {
    "transaction_id",
    "order_id",
    "invoice_number",
    "invoice_no",
    "invoice no",
    "bill_no",
}
TIMESTAMP_COLUMNS = {"timestamp", "created_at"}
DATE_COLUMNS = {"order_date", "date"}
TIME_COLUMNS = {"order_time", "time"}
AMOUNT_COLUMNS = {"amount", "total_amount", "basket_value_inr", "gmv", "nmv", "net_amount"}
STORE_COLUMNS = {"store_id", "store_name"}
SUPPORTED_EXTENSIONS = {".csv", ".xlsx", ".xls"}


class POSImportError(ValueError):
    pass


def parse_pos_file(file_path: Path, store_id: str) -> list[dict[str, Any]]:
    suffix = file_path.suffix.lower()

    if suffix not in SUPPORTED_EXTENSIONS:
        raise POSImportError("Unsupported POS file format. Use .csv, .xlsx, or .xls.")

    try:
        import pandas as pd
    except ImportError as exc:
        raise POSImportError("POS parsing requires pandas and openpyxl/xlrd dependencies.") from exc

    try:
        if suffix == ".csv":
            frame = pd.read_csv(file_path)
        else:
            frame = pd.read_excel(file_path)
    except Exception as exc:
        raise POSImportError(f"POS file could not be read: {exc}") from exc

    if frame.empty:
        return []

    transactions = []
    errors = []

    for index, raw_row in enumerate(frame.to_dict(orient="records"), start=1):
        try:
            transactions.append(normalize_pos_columns(raw_row, store_id=store_id, source_file=file_path.name))
        except Exception as exc:
            errors.append(f"row {index}: {exc}")

    if not transactions and errors:
        raise POSImportError("; ".join(errors[:5]))

    return transactions


def normalize_pos_columns(
    row: dict[str, Any],
    store_id: str | None = None,
    source_file: str | None = None,
) -> dict[str, Any]:
    normalized = {_normalize_column_name(key): value for key, value in row.items()}

    transaction_id = _first_value(normalized, TRANSACTION_ID_COLUMNS)
    timestamp = _timestamp_from_row(normalized)
    amount = _amount_from_row(normalized)
    row_store_id = _first_value(normalized, STORE_COLUMNS) or store_id

    if not timestamp:
        raise POSImportError("timestamp column was missing")

    if amount is None:
        raise POSImportError("amount column was missing")

    if not row_store_id:
        raise POSImportError("store_id was missing")

    return {
        "transaction_id": str(transaction_id).strip() if transaction_id is not None and str(transaction_id).strip() else None,
        "store_id": str(row_store_id).strip(),
        "timestamp": timestamp,
        "amount": amount,
        "source_file": source_file,
        "raw_row": _json_safe_row(row),
    }


async def save_transactions(collection: Any, transactions: list[dict[str, Any]]) -> dict[str, int]:
    inserted = 0
    duplicates = 0
    failed = 0

    for transaction in transactions:
        try:
            if transaction.get("transaction_id"):
                result = await collection.update_one(
                    {"store_id": transaction["store_id"], "transaction_id": transaction["transaction_id"]},
                    {"$setOnInsert": transaction},
                    upsert=True,
                )
                if getattr(result, "upserted_id", None) is None and getattr(result, "matched_count", 0):
                    duplicates += 1
                    continue
            else:
                await collection.insert_one(transaction)
            inserted += 1
        except DuplicateKeyError:
            duplicates += 1
        except Exception:
            failed += 1

    return {"inserted": inserted, "duplicates": duplicates, "failed": failed}


def _normalize_column_name(value: Any) -> str:
    return re.sub(r"[\s\-]+", "_", str(value).strip().lower())


def _first_value(row: dict[str, Any], names: set[str]) -> Any:
    for name in names:
        value = row.get(_normalize_column_name(name))
        if _has_value(value):
            return value

    return None


def _timestamp_from_row(row: dict[str, Any]) -> datetime | None:
    direct = _first_value(row, TIMESTAMP_COLUMNS)
    if _has_value(direct):
        return _parse_datetime(direct)

    date_value = _first_value(row, DATE_COLUMNS)
    time_value = _first_value(row, TIME_COLUMNS)

    if _has_value(date_value) and _has_value(time_value):
        return _parse_datetime(f"{date_value} {time_value}")

    if _has_value(date_value):
        return _parse_datetime(date_value)

    return None


def _amount_from_row(row: dict[str, Any]) -> float | None:
    value = _first_value(row, AMOUNT_COLUMNS)
    if not _has_value(value):
        return None

    text = str(value).strip().replace(",", "")
    text = re.sub(r"[^0-9.\-]", "", text)
    if not text:
        return None

    return float(text)


def _parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            parsed = None

    if isinstance(parsed, datetime):
        if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
            return parsed.replace(tzinfo=timezone.utc)

        return parsed.astimezone(timezone.utc)

    try:
        import pandas as pd

        parsed = pd.to_datetime(value, errors="raise")
        if hasattr(parsed, "to_pydatetime"):
            parsed = parsed.to_pydatetime()
    except Exception as exc:
        raise POSImportError(f"timestamp could not be parsed from {value!r}") from exc

    if not isinstance(parsed, datetime):
        raise POSImportError(f"timestamp could not be parsed from {value!r}")

    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        return parsed.replace(tzinfo=timezone.utc)

    return parsed.astimezone(timezone.utc)


def _has_value(value: Any) -> bool:
    if value is None:
        return False

    if isinstance(value, float) and math.isnan(value):
        return False

    return str(value).strip() != ""


def _json_safe_row(row: dict[str, Any]) -> dict[str, Any]:
    safe = {}
    for key, value in row.items():
        if not _has_value(value):
            safe[str(key)] = None
        elif isinstance(value, datetime):
            safe[str(key)] = value.isoformat()
        else:
            safe[str(key)] = value.item() if hasattr(value, "item") else value

    return safe
