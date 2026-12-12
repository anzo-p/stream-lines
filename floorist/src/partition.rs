use std::{fmt, num::NonZeroU32, ops::Range, str::FromStr};

use anyhow::{Context, Result};
use chrono::{DateTime, Datelike, Months, NaiveDate, NaiveTime, TimeDelta, Utc};
use serde::{Deserialize, Serialize};

pub const KEY: &str = "partition_start";
pub(crate) type Window = Range<DateTime<Utc>>;

/// The span of one Parquet file and its Athena partition: a UTC calendar month or year,
/// or a fixed number of days counted from the archive start.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum PartitionPeriod {
    Month,
    Year,
    Days(NonZeroU32),
}

/// Reads an ISO 8601 duration: P1M, P1Y, or a whole number of days such as P7D.
impl FromStr for PartitionPeriod {
    type Err = anyhow::Error;

    fn from_str(value: &str) -> Result<Self> {
        match value {
            "P1M" => Ok(Self::Month),
            "P1Y" => Ok(Self::Year),
            _ => value
                .strip_prefix('P')
                .and_then(|days| days.strip_suffix('D'))
                .and_then(|days| days.parse().ok())
                .map(Self::Days)
                .with_context(|| {
                    format!("use P1M, P1Y or a positive number of days such as P7D, got {value}")
                }),
        }
    }
}

impl fmt::Display for PartitionPeriod {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Month => write!(f, "P1M"),
            Self::Year => write!(f, "P1Y"),
            Self::Days(days) => write!(f, "P{days}D"),
        }
    }
}

impl PartitionPeriod {
    pub fn start(self, anchor: NaiveDate, date: NaiveDate) -> Result<NaiveDate> {
        match self {
            Self::Month => date.with_day(1),
            Self::Year => NaiveDate::from_ymd_opt(date.year(), 1, 1),
            Self::Days(days) => {
                let elapsed = (date - anchor).num_days();
                let offset = elapsed.rem_euclid(i64::from(days.get()));
                date.checked_sub_signed(TimeDelta::days(offset))
            }
        }
        .context("partition start is out of range")
    }

    pub fn end(self, start: NaiveDate) -> Result<NaiveDate> {
        match self {
            Self::Month => start.checked_add_months(Months::new(1)),
            Self::Year => start.checked_add_months(Months::new(12)),
            Self::Days(days) => start.checked_add_signed(TimeDelta::days(i64::from(days.get()))),
        }
        .context("partition end is out of range")
    }

    pub(crate) fn window(
        self,
        archive_start: DateTime<Utc>,
        progress: DateTime<Utc>,
        cutoff: DateTime<Utc>,
    ) -> Result<Window> {
        let start = self.start(archive_start.date_naive(), progress.date_naive())?;
        let from = start.and_time(NaiveTime::MIN).and_utc().max(archive_start);
        let to = self.end(start)?.and_time(NaiveTime::MIN).and_utc();
        Ok(from..to.min(cutoff))
    }

    pub fn projection_interval(self) -> (u32, &'static str) {
        match self {
            Self::Month => (1, "MONTHS"),
            Self::Year => (1, "YEARS"),
            Self::Days(days) => (days.get(), "DAYS"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn time(value: &str) -> DateTime<Utc> {
        value.parse().unwrap()
    }

    #[test]
    fn reads_and_writes_iso_durations() {
        for value in ["P1M", "P1Y", "P7D"] {
            assert_eq!(value.parse::<PartitionPeriod>().unwrap().to_string(), value);
        }
        for invalid in ["P0D", "P2M", "P1W", "month", "7d", "P-1D"] {
            assert!(invalid.parse::<PartitionPeriod>().is_err(), "{invalid}");
        }
    }

    #[test]
    fn yearly_partitions_follow_calendar_years() {
        let year = PartitionPeriod::Year;
        let from = time("2016-06-15T00:00:00Z");
        // The first partition starts at the archive start, later ones on January 1.
        assert_eq!(
            year.window(from, from, time("2026-12-12T00:00:00Z"))
                .unwrap(),
            from..time("2017-01-01T00:00:00Z")
        );
        assert_eq!(
            year.window(
                from,
                time("2024-01-01T00:00:00Z"),
                time("2026-12-12T00:00:00Z")
            )
            .unwrap(),
            time("2024-01-01T00:00:00Z")..time("2025-01-01T00:00:00Z")
        );
        // The current year ends at the cutoff.
        assert_eq!(
            year.window(
                from,
                time("2026-01-01T00:00:00Z"),
                time("2026-12-12T00:00:00Z")
            )
            .unwrap(),
            time("2026-01-01T00:00:00Z")..time("2026-12-12T00:00:00Z")
        );
        assert_eq!(year.projection_interval(), (1, "YEARS"));
    }
}
