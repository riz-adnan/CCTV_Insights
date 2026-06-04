from datetime import timezone

import pytest

from app.services.pos_importer import POSImportError, normalize_pos_columns


def test_normalize_pos_columns_supports_flexible_names():
    transaction = normalize_pos_columns(
        {
            "Invoice No": "INV-1001",
            "Order Date": "2026-04-10",
            "Order Time": "14:38:12",
            "GMV": "1,240.00",
        },
        store_id="store-1",
        source_file="sales.csv",
    )

    assert transaction["transaction_id"] == "INV-1001"
    assert transaction["store_id"] == "store-1"
    assert transaction["timestamp"].tzinfo is not None
    assert transaction["timestamp"].astimezone(timezone.utc).isoformat().startswith("2026-04-10T14:38:12")
    assert transaction["amount"] == 1240.0
    assert transaction["source_file"] == "sales.csv"
    assert transaction["raw_row"]["GMV"] == "1,240.00"


def test_normalize_pos_columns_requires_timestamp():
    with pytest.raises(POSImportError, match="timestamp"):
        normalize_pos_columns({"bill_no": "B-1", "amount": 10}, store_id="store-1")
