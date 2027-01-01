import logging
from dataclasses import dataclass, replace
from datetime import date
from typing import Iterator, List

from narwhal.sources.influx.client import InfluxHandle
from narwhal.sources.influx.helpers import compose_default_range
from narwhal.sources.influx.query_result import QueryResult


@dataclass(frozen=True)
class VixData(QueryResult):
    day: date
    value: float
    days_since_vix_over_20: int
    days_since_vix_over_30: int
    days_since_vix_over_40: int


def _flux(bucket: str) -> str:
    return f'''
from(bucket: "{bucket}")
  |> {compose_default_range()}
  |> filter(fn: (r) => r._measurement == "economic-series-daily")
  |> filter(fn: (r) => r.ticker == "VIXCLS")
  |> filter(fn: (r) => r._field == "value")
  |> keep(columns: ["_time", "_value"])
'''.strip()


def _add_days_since_elevated(rows: list[VixData]) -> list[VixData]:
    rows = sorted(rows, key=lambda r: r.day)
    out: list[VixData] = []
    days = {
        20: 0,
        30: 0,
        40: 0,
    }

    for row in rows:
        days[20] = 0 if row.value >= 20 else days[20] + 1
        days[30] = 0 if row.value >= 30 else days[30] + 1
        days[40] = 0 if row.value >= 40 else days[40] + 1

        out.append(
            replace(
                row,
                days_since_vix_over_20=days[20],
                days_since_vix_over_30=days[30],
                days_since_vix_over_40=days[40],
            )
        )

    return out


def vix_query(h: InfluxHandle) -> Iterator[VixData]:
    logger = logging.getLogger(__name__)

    table_list = h.query_api.query(_flux(h.bucket))

    out: List[VixData] = []
    for table in table_list:
        for record in table.records:
            t = record.get_time()
            v = record.get_value()

            if t is None or v is None:
                continue

            out.append(
                VixData(
                    day=t.date(),
                    value=v,
                    days_since_vix_over_20=0,
                    days_since_vix_over_30=0,
                    days_since_vix_over_40=0,
                )
            )

    out = _add_days_since_elevated(out)
    logger.info("Applied days since elevated vix")

    logger.info(f"Processed {len(out)} Vix records from InfluxDB query")

    yield from out
