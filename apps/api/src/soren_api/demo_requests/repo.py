"""Store demo requests through the database function open to `anon`."""

from typing import Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from soren_api.core.db import anonymous_tx
from soren_api.demo_requests.schemas import CONSENT_VERSION, DemoRequestIn


class DemoRequestRepository(Protocol):
    async def create(self, payload: DemoRequestIn) -> UUID: ...


class SqlDemoRequestRepository:
    """Calls `soren.create_demo_request`; the table itself stays private to `service_role`."""

    def __init__(self, engine: AsyncEngine | None = None) -> None:
        self.engine = engine

    async def create(self, payload: DemoRequestIn) -> UUID:
        async with anonymous_tx({}, self.engine) as connection:
            created = await connection.scalar(
                text(
                    "select soren.create_demo_request("
                    ":name, :email, :company, :role, cast(:systems as text[]), :phone, :message, "
                    ":locale, :consent_version)"
                ),
                {
                    "name": payload.name,
                    "email": payload.email,
                    "company": payload.company,
                    "role": payload.role,
                    "systems": list(payload.systems),
                    "phone": payload.phone,
                    "message": payload.message,
                    "locale": payload.locale,
                    "consent_version": CONSENT_VERSION,
                },
            )
            if created is None:
                raise RuntimeError("create_demo_request returned no id")
            return UUID(str(created))


def get_demo_request_repository() -> DemoRequestRepository:
    return SqlDemoRequestRepository()
