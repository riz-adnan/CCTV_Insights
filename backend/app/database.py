from dataclasses import dataclass, field

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo import ASCENDING
from qdrant_client import AsyncQdrantClient

from app.config import Settings


@dataclass
class ServiceStatus:
    connected: bool = False
    error: str | None = None


@dataclass
class DatabaseClients:
    settings: Settings
    mongo_client: AsyncIOMotorClient | None = None
    mongo_db: AsyncIOMotorDatabase | None = None
    qdrant_client: AsyncQdrantClient | None = None
    mongo_status: ServiceStatus = field(default_factory=ServiceStatus)
    qdrant_status: ServiceStatus = field(default_factory=ServiceStatus)

    async def connect(self) -> None:
        await self.connect_mongo()
        await self.connect_qdrant()

    async def connect_mongo(self) -> None:
        try:
            self.mongo_client = AsyncIOMotorClient(
                self.settings.mongodb_uri,
                serverSelectionTimeoutMS=5000,
            )
            await self.mongo_client.admin.command("ping")
            self.mongo_db = self.mongo_client[self.settings.mongodb_database]
            await self.mongo_db.stores.create_index(
                [("store_name_normalized", ASCENDING)],
                unique=True,
                name="unique_store_name",
            )
            await self.mongo_db.events.create_index(
                [("event_id", ASCENDING)],
                unique=True,
                name="unique_event_id",
            )
            await self.mongo_db.events.create_index(
                [("store_id", ASCENDING), ("timestamp", ASCENDING)],
                name="store_timestamp",
            )
            await self.mongo_db.events.create_index(
                [("store_id", ASCENDING), ("visitor_id", ASCENDING)],
                name="store_visitor",
            )
            await self.mongo_db.events.create_index(
                [("store_id", ASCENDING), ("event_type", ASCENDING)],
                name="store_event_type",
            )
            await self.mongo_db.pos_transactions.create_index(
                [("store_id", ASCENDING), ("timestamp", ASCENDING)],
                name="pos_store_timestamp",
            )
            await self.mongo_db.pos_transactions.create_index(
                [("store_id", ASCENDING), ("transaction_id", ASCENDING)],
                unique=True,
                name="unique_store_transaction",
            )
            await self.mongo_db.pos_transactions.create_index(
                [("transaction_id", ASCENDING)],
                unique=True,
                sparse=True,
                name="unique_transaction_id",
            )
            await self.mongo_db.zones.create_index(
                [("store_id", ASCENDING), ("zone_id", ASCENDING)],
                unique=True,
                name="unique_store_zone",
            )
            await self.mongo_db.zones.create_index(
                [("store_id", ASCENDING), ("status", ASCENDING)],
                name="store_zone_status",
            )
            self.mongo_status = ServiceStatus(connected=True)
        except Exception as exc:
            self.mongo_status = ServiceStatus(connected=False, error=str(exc))

    async def connect_qdrant(self) -> None:
        try:
            self.qdrant_client = AsyncQdrantClient(
                url=self.settings.qdrant_url,
                api_key=self.settings.qdrant_api_key,
                timeout=self.settings.qdrant_timeout,
            )
            await self.qdrant_client.get_collections()
            self.qdrant_status = ServiceStatus(connected=True)
        except Exception as exc:
            self.qdrant_status = ServiceStatus(connected=False, error=str(exc))

    async def close(self) -> None:
        if self.mongo_client:
            self.mongo_client.close()

        if self.qdrant_client:
            await self.qdrant_client.close()

    def health(self) -> dict[str, dict[str, bool | str | None]]:
        return {
            "mongodb": {
                "connected": self.mongo_status.connected,
                "error": self.mongo_status.error,
            },
            "qdrant": {
                "connected": self.qdrant_status.connected,
                "error": self.qdrant_status.error,
            },
        }
