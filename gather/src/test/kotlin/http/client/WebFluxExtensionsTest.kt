package http.client

import net.anzop.gather.http.client.WebFluxExtensions.messagesWithCauses
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test

internal class WebFluxExtensionsTest {

    @Test
    fun `tells why a request failed, from the causes of its exception`() {
        val limit = IllegalStateException("Exceeded limit on max bytes to buffer : 262144")
        val failure = RuntimeException("200 OK from GET https://api.stlouisfed.org/fred/series/observations", limit)

        assertThat(failure.messagesWithCauses()).isEqualTo(
            "200 OK from GET https://api.stlouisfed.org/fred/series/observations: Exceeded limit on max bytes to buffer : 262144"
        )
    }

    @Test
    fun `leaves out a cause that repeats the message before it`() {
        val refused = IllegalStateException("Connection refused")

        assertThat(RuntimeException("Connection refused", refused).messagesWithCauses()).isEqualTo("Connection refused")
    }
}
