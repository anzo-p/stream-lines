package net.anzop.gather.http.server

import net.anzop.gather.runner.AppRunner
import net.anzop.gather.runner.FetchMarketDataAndProcessIndex
import net.anzop.gather.runner.RedoIndex
import net.anzop.gather.runner.RunCommandResult
import org.springframework.http.HttpStatus
import org.springframework.http.ResponseEntity
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController

@RestController
@RequestMapping("/api/admin/maintenance")
class TaskController(
    private val appRunner: AppRunner,
) {
    @PostMapping("/market-data/fetch")
    fun fetchAll(): HttpResponse =
        handleAndRespond {
            appRunner.dispatchRunCommand(FetchMarketDataAndProcessIndex)
        }

    @PostMapping("/market-data/redo-index")
    fun redoIndex(): HttpResponse =
        handleAndRespond {
            appRunner.dispatchRunCommand(RedoIndex)
        }

    private inline fun handleAndRespond(task: () -> RunCommandResult): HttpResponse =
        when (val result = task()) {
            RunCommandResult.DISPATCHED ->
                ResponseEntity.noContent().build()

            RunCommandResult.ALREADY_RUNNING, RunCommandResult.LOCK_UNAVAILABLE ->
                ResponseEntity
                    .status(HttpStatus.CONFLICT)
                    .body(mapOf("error" to result.message))
        }
}
