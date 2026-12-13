package net.anzop.gather.helpers.date

import java.time.DayOfWeek
import java.time.LocalDate
import java.time.MonthDay

private data class IrregularHoliday(val date: LocalDate)

private data class VariableRegularHoliday(val month: Int, val dayOfWeek: DayOfWeek, val n: Int)

private val irregularHolidays: Set<IrregularHoliday> = setOf(
    // Good Fridays
    IrregularHoliday(LocalDate.of(2016, 3, 25)),
    IrregularHoliday(LocalDate.of(2017, 4, 14)),
    IrregularHoliday(LocalDate.of(2018, 3, 30)),
    IrregularHoliday(LocalDate.of(2019, 4, 19)),
    IrregularHoliday(LocalDate.of(2020, 4, 10)),
    IrregularHoliday(LocalDate.of(2021, 4, 2)),
    IrregularHoliday(LocalDate.of(2022, 4, 15)),
    IrregularHoliday(LocalDate.of(2023, 4, 7)),
    IrregularHoliday(LocalDate.of(2024, 3, 29)),
    IrregularHoliday(LocalDate.of(2025, 4, 18)),
    IrregularHoliday(LocalDate.of(2026, 4, 3)),

    // Juneteenth National Independence Day, since 2022
    IrregularHoliday(LocalDate.of(2022, 6, 19)),
    IrregularHoliday(LocalDate.of(2023, 6, 19)),
    IrregularHoliday(LocalDate.of(2024, 6, 19)),
    IrregularHoliday(LocalDate.of(2025, 6, 19)),
    IrregularHoliday(LocalDate.of(2026, 6, 19)),

    // Mourning of George H. W. Bush
    IrregularHoliday(LocalDate.of(2018, 12, 5)),

    // Mourning of Jimmy Carter
    IrregularHoliday(LocalDate.of(2025, 1, 9)),

    // Holidays moved off a weekend
    IrregularHoliday(LocalDate.of(2016, 12, 26)),
    IrregularHoliday(LocalDate.of(2017, 1, 2)),
    IrregularHoliday(LocalDate.of(2020, 7, 3)),
    IrregularHoliday(LocalDate.of(2021, 7, 5)),
    IrregularHoliday(LocalDate.of(2021, 12, 24)),
    IrregularHoliday(LocalDate.of(2022, 6, 20)),
    IrregularHoliday(LocalDate.of(2022, 12, 26)),
    IrregularHoliday(LocalDate.of(2023, 1, 2)),
    IrregularHoliday(LocalDate.of(2026, 7, 3)),
)

private val fixedRegularHolidays: Set<Pair<Int, Int>> = setOf(
    "1.1",   // New Year's Day
    "4.7",   // Independence Day
    "25.12", // Christmas Day
)
    .map {
        it.split(".")
            .let { (m, d) -> m.toInt() to d.toInt() }
    }
    .toSet()

private val thanksgivingDay = VariableRegularHoliday(11, DayOfWeek.THURSDAY, 4)

private val variableHolidays: Set<VariableRegularHoliday> = setOf(
    VariableRegularHoliday(1, DayOfWeek.MONDAY, 3),    // Martin Luther King Jr. Day
    VariableRegularHoliday(2, DayOfWeek.MONDAY, 3),    // Washington's Birthday
    VariableRegularHoliday(5, DayOfWeek.MONDAY, -1),   // Memorial Day
    VariableRegularHoliday(9, DayOfWeek.MONDAY, 1),    // Labor Day
    thanksgivingDay,
)

fun LocalDate.isHoliday(): Boolean {
    val fixed = fixedRegularHolidays.contains(this.dayOfMonth to this.monthValue)

    val variable = variableHolidays.any { isOn(it) }

    val irregular = irregularHolidays.any { it.date.equals(this) }

    return fixed || variable || irregular
}

private fun LocalDate.isOn(holiday: VariableRegularHoliday): Boolean {
    val (month, dayOfWeek, n) = holiday
    return this.monthValue == month && this.dayOfWeek == dayOfWeek && run {
        if (n > 0) {
            (n - 1) * 7 < this.dayOfMonth && n * 7 >= this.dayOfMonth
        } else {
            this.dayOfMonth > this.lengthOfMonth() - 7
        }
    }
}

private val earlyCloseDays: Set<MonthDay> = setOf(
    MonthDay.of(7, 3),   // Independence Day eve
    MonthDay.of(12, 24), // Christmas Eve
)

fun LocalDate.isEarlyClose(): Boolean =
    !isWeekend() && !isHoliday() &&
        (MonthDay.from(this) in earlyCloseDays || minusDays(1).isOn(thanksgivingDay))
