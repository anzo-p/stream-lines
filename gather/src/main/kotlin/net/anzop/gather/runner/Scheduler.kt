package net.anzop.gather.runner

import org.slf4j.LoggerFactory
import org.springframework.context.annotation.Profile
import org.springframework.scheduling.annotation.Scheduled
import org.springframework.stereotype.Component

private const val NEW_YORK = "America/New_York"

// Alpaca's data trails the clock by 15 minutes, so at 20 past the hour the bar that ended on the hour
// is complete. The run at 09:55 brings the session's first minutes. With the batch profile, Infra
// schedules the runs instead: infra/lib/pipeline/schedules.ts.
@Component
@Profile("!batch")
class Scheduler(private val appRunner: AppRunner) {
    private val logger = LoggerFactory.getLogger(Scheduler::class.java)

    @Scheduled(cron = "0 20 8-18 * * MON-FRI", zone = NEW_YORK)
    @Scheduled(cron = "0 55 9 * * MON-FRI", zone = NEW_YORK)
    fun scheduledJob() {
        logger.info("Scheduled task running...")
        appRunner.dispatchRunCommand(FetchMarketDataAndProcessIndex)
        logger.info("Scheduled task done.")
    }
}
