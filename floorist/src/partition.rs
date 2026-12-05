use std::{num::NonZeroU32, ops::Range, str::FromStr};

use anyhow::{Context, Result};
use chrono::{DateTime, Datelike, Months, NaiveDate, NaiveTime, TimeDelta, Utc};
use serde::{Deserialize, Serialize};

pub const KEY: &str = "partition_start";
pub(crate) type Window = Range<DateTime<Utc>>;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub enum PartitionPeriod {
    #[default]
    Month,
    Days(NonZeroU32),
}

impl FromStr for PartitionPeriod {
    type Err = anyhow::Error;

    fn from_str(value: &str) -> Result<Self> {
        if value == "month" {
            return Ok(Self::Month);
        }
        value
            .strip_suffix('d')
            .and_then(|days| days.parse().ok())
            .map(Self::Days)
            .context("use 'month' or a positive number of days such as '7d'")
    }
}

impl PartitionPeriod {
    pub fn start(self, anchor: NaiveDate, date: NaiveDate) -> Result<NaiveDate> {
        match self {
            Self::Month => date.with_day(1),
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
            Self::Days(days) => (days.get(), "DAYS"),
        }
    }
}
