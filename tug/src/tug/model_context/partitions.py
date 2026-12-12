"""Published partitions: each holds a calendar month, a calendar year or a fixed number of days."""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
DAYS = re.compile(r"P([1-9][0-9]*)D")


def parse_iso_date(value: str) -> date:
    if not DAY.fullmatch(value):
        raise ValueError("Expected YYYY-MM-DD")
    return date.fromisoformat(value)


@dataclass(frozen=True)
class PartitionPeriod:
    """The span of one partition. unit and length are also Glue's projection interval."""

    unit: Literal["MONTHS", "YEARS", "DAYS"]
    length: int

    @classmethod
    def parse(cls, value: str) -> "PartitionPeriod":
        """Reads an ISO 8601 duration: P1M, P1Y, or a whole number of days such as P7D."""
        if value == "P1M":
            return cls("MONTHS", 1)
        if value == "P1Y":
            return cls("YEARS", 1)
        days = DAYS.fullmatch(value)
        if days:
            return cls("DAYS", int(days[1]))
        raise ValueError(f"Use P1M, P1Y or a positive number of days such as P7D, got {value}")

    def __str__(self) -> str:
        return {"MONTHS": "P1M", "YEARS": "P1Y"}.get(self.unit, f"P{self.length}D")

    def start_of(self, day: date, anchor: date) -> date:
        """The start of the partition holding day. Day partitions count from anchor."""
        if self.unit == "MONTHS":
            return day.replace(day=1)
        if self.unit == "YEARS":
            return day.replace(month=1, day=1)
        return day - timedelta(days=(day - anchor).days % self.length)


@dataclass(frozen=True)
class Partitions:
    """The published partitions of one table, keyed by their start dates first through latest."""

    period: PartitionPeriod
    first: date
    latest: date

    def start_of(self, day: date) -> date:
        # Days before the first partition match no partition key.
        if day < self.first:
            return day
        return self.period.start_of(day, self.first)
