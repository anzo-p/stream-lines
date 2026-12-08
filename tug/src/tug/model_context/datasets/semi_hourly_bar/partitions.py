"""Calendar partitions for the published semi-hourly bars."""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional, cast

PARTITION_KEY = "partition_start"
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def parse_iso_date(value: str) -> date:
    if not DAY.fullmatch(value):
        raise ValueError("Expected YYYY-MM-DD")
    return date.fromisoformat(value)


@dataclass(frozen=True)
class BarPartitions:
    first: Optional[date] = None
    latest: Optional[date] = None
    days: Optional[int] = None

    def start_of(self, day: date) -> date:
        # Partition pruning calls this only for a known layout.
        first = cast(date, self.first)
        if day < first:
            return day
        if self.days is None:
            return day.replace(day=1)
        return day - timedelta(days=(day - first).days % self.days)
