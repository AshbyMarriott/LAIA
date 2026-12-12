"""GET /api/notifications/schedule: what the phone should schedule next."""

from __future__ import annotations

from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from laia.api.auth import require_api_key
from laia.db import get_session
from laia.notifications.schemas import NotificationSchedule
from laia.notifications.service import MAX_ITEMS, NotificationScheduler
from laia.services.calendar import CalendarService

router = APIRouter(
    prefix="/api/notifications",
    tags=["notifications"],
    dependencies=[Depends(require_api_key)],
)


@router.get("/schedule", response_model=NotificationSchedule)
async def get_schedule(
    tz: str = Query(description="The phone's IANA timezone, for summaries and wording"),
    summary_time: time | None = Query(
        default=None, description="Local time for morning summaries, HH:MM. Omit for none."
    ),
    limit: int = Query(default=60, ge=1, le=MAX_ITEMS),
    session: AsyncSession = Depends(get_session),
) -> NotificationSchedule:
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Invalid IANA timezone: {tz}"
        ) from exc
    now = datetime.now(tz=UTC)
    scheduler = NotificationScheduler(CalendarService(session))
    items = await scheduler.schedule(zone=zone, summary_time=summary_time, limit=limit, now=now)
    return NotificationSchedule(items=items, generated_at=now)
