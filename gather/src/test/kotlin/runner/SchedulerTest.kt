package runner

import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.ZonedDateTime
import net.anzop.gather.runner.Scheduler
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test
import org.springframework.scheduling.annotation.Scheduled
import org.springframework.scheduling.support.CronExpression

internal class SchedulerTest {

    private val newYork = ZoneId.of("America/New_York")

    private fun runsOn(date: LocalDate): List<LocalTime> {
        val midnight = date.atStartOfDay(newYork)
        return Scheduler::class.java
            .getMethod("scheduledJob")
            .getAnnotationsByType(Scheduled::class.java)
            .flatMap { schedule ->
                val cron = CronExpression.parse(schedule.cron)
                val zone = ZoneId.of(schedule.zone)
                generateSequence(cron.next(midnight.withZoneSameInstant(zone))) { cron.next(it) }
                    .map { it.withZoneSameInstant(newYork) }
                    .takeWhile { it.toLocalDate() == date }
                    .map(ZonedDateTime::toLocalTime)
                    .toList()
            }
            .sorted()
    }

    @Test
    fun `runs at 20 past every hour from 08 20 to 18 20 New York time, and at 09 55`() {
        val expected = ((8..18).map { LocalTime.of(it, 20) } + LocalTime.of(9, 55)).sorted()
        // A Monday in winter and one in summer, so the times hold across daylight saving time.
        assertThat(runsOn(LocalDate.of(2027, 1, 4))).isEqualTo(expected)
        assertThat(runsOn(LocalDate.of(2027, 7, 5))).isEqualTo(expected)
    }

    @Test
    fun `does not run on weekends`() {
        assertThat(runsOn(LocalDate.of(2027, 1, 9))).isEmpty()
        assertThat(runsOn(LocalDate.of(2027, 1, 10))).isEmpty()
    }
}
