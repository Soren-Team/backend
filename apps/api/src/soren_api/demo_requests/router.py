"""Public demo request endpoint used by the landing form (#131)."""

import os
from functools import lru_cache
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, status

from soren_api.core import request_meta
from soren_api.core.rate_limit import TokenBucketLimiter, check_rate
from soren_api.demo_requests.repo import DemoRequestRepository, get_demo_request_repository
from soren_api.demo_requests.schemas import DemoRequestAccepted, DemoRequestIn

router = APIRouter(prefix="/api/v1/public", tags=["public"])

Repository = Annotated[DemoRequestRepository, Depends(get_demo_request_repository)]


@lru_cache
def get_demo_limiter() -> TokenBucketLimiter:
    per_minute = max(1, int(os.environ.get("DEMO_RATE_LIMIT_PER_MINUTE", "5")))
    return TokenBucketLimiter(per_minute, per_minute)


Limiter = Annotated[TokenBucketLimiter, Depends(get_demo_limiter)]


@router.post(
    "/demo-requests",
    status_code=status.HTTP_201_CREATED,
    response_model=DemoRequestAccepted,
)
async def create_demo_request(
    payload: DemoRequestIn,
    request: Request,
    repository: Repository,
    limiter: Limiter,
) -> DemoRequestAccepted:
    ip = request_meta.describe(request).get("ip", "unknown")
    check_rate(limiter, f"demo:{ip}")
    # Honeypot filled: pretend success without writing or revealing the trap.
    if payload.website:
        return DemoRequestAccepted(id=uuid4())
    created = await repository.create(payload)
    return DemoRequestAccepted(id=created)
