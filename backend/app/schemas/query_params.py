"""Bounded types for query parameters every list endpoint takes.

A plain ``int`` accepts a number no database column or OFFSET can hold, and
the request then fails in the driver. Declare paging with these instead; a
value outside the range is an ordinary 422::

    async def list_things(page: PageNumber = 1, limit: int = Query(20, ge=1, le=100)):
"""
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Query
from pydantic import AfterValidator

# A 32-bit column's maximum: far past any real page, and times any page size
# it still fits the 64-bit OFFSET.
INT_MAX = 2_147_483_647

PageNumber = Annotated[int, Query(ge=1, le=INT_MAX, description="Page number, from 1")]
PageOffset = Annotated[int, Query(ge=0, le=INT_MAX, description="Number of items to skip")]
VersionNumber = Annotated[int, Query(ge=1, le=INT_MAX)]
# For endpoints that cut a larger page down to their own maximum.
ClampedLimit = Annotated[int, Query(ge=1, le=INT_MAX, description="Most items to return; cut to the endpoint's maximum")]
# What clients send from Date.getTimezoneOffset(): no zone is a day away from UTC.
TzOffsetMinutes = Annotated[int, Query(ge=-1440, le=1440, description="Minutes ahead of UTC")]


def _in_calendar_range(value: datetime) -> datetime:
    if not 1970 <= value.year <= 2100:
        raise ValueError("The date must be between 1970 and 2100")
    return value


# Room on both sides for the period before the range and for time zones.
BoundedDatetime = Annotated[datetime, AfterValidator(_in_calendar_range)]


def _convertible(value: datetime) -> datetime:
    try:
        value.astimezone(timezone.utc) if value.tzinfo else None
    except OverflowError:
        raise ValueError("The date is out of range")
    return value


# For a plain comparison: any date there is a UTC time for, 0001 and 9999 as
# "no limit" included.
OpenDatetime = Annotated[datetime, AfterValidator(_convertible)]
