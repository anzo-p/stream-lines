package config

import com.sun.net.httpserver.HttpServer
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.URI
import java.time.DayOfWeek
import java.time.LocalDate
import net.anzop.gather.config.FredConfig
import net.anzop.gather.dto.economics.SeriesObservationsResponse
import net.anzop.gather.http.client.WebClientFactory
import net.anzop.gather.http.client.WebFluxExtensions.getRequest
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test

internal class FredWebClientTest {

    private val weekdaysSince2016 = generateSequence(LocalDate.of(2016, 1, 4)) { it.plusDays(1) }
        .takeWhile { it <= LocalDate.of(2026, 12, 31) }
        .filter { it.dayOfWeek != DayOfWeek.SATURDAY && it.dayOfWeek != DayOfWeek.SUNDAY }
        .toList()

    @Test
    fun `reads the whole history of a series since 2016 in one response`() {
        val observations = weekdaysSince2016.joinToString(",") {
            """{"realtime_start":"2026-12-31","realtime_end":"2026-12-31","date":"$it","value":"20.70"}"""
        }
        val body = """{"count":${weekdaysSince2016.size},"observations":[$observations]}""".toByteArray()
        assertThat(body.size).describedAs("history size in bytes, over WebClient's default buffer").isGreaterThan(256 * 1024)

        val server = HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0).apply {
            createContext("/fred/series/observations") { exchange ->
                exchange.responseHeaders.add("Content-Type", "application/json")
                exchange.sendResponseHeaders(200, body.size.toLong())
                exchange.responseBody.use { it.write(body) }
            }
            start()
        }
        try {
            val client = FredConfig(WebClientFactory()).fredWebClient()
            val uri = URI.create("http://127.0.0.1:${server.address.port}/fred/series/observations")

            assertThat(client.getRequest<SeriesObservationsResponse>(uri)?.observations).hasSize(weekdaysSince2016.size)
        } finally {
            server.stop(0)
        }
    }
}
