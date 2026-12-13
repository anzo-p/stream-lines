package config

import net.anzop.gather.config.CompaniesConfig
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test
import org.springframework.boot.autoconfigure.AutoConfigurations
import org.springframework.boot.autoconfigure.context.ConfigurationPropertiesAutoConfiguration
import org.springframework.boot.autoconfigure.validation.ValidationAutoConfiguration
import org.springframework.boot.env.YamlPropertySourceLoader
import org.springframework.boot.test.context.runner.ApplicationContextRunner
import org.springframework.core.io.ByteArrayResource
import org.springframework.core.io.ClassPathResource
import org.springframework.core.io.Resource

internal class CompaniesConfigTest {

    @Test
    fun `loads the companies shared in protocol`() {
        contextWith(ClassPathResource("protocol/companies.yaml")).run { context ->
            val companies = context.getBean(CompaniesConfig::class.java).companies

            assertThat(companies).isNotEmpty
            assertThat(companies.single { it.name == "Alphabet, Inc." }.securities.map { it.ticker })
                .containsExactly("GOOGL", "GOOG")
        }
    }

    @Test
    fun `rejects a ticker listed twice`() {
        assertRejected("Duplicate symbols: [AAA]", "First" to listOf("AAA"), "Second" to listOf("AAA"))
    }

    @Test
    fun `rejects a company listed twice`() {
        assertRejected("duplicate company: First", "First" to listOf("AAA"), "First" to listOf("BBB"))
    }

    @Test
    fun `rejects several securities of a company without a series`() {
        assertRejected("First (Series: null)", "First" to listOf("AAA", "BBB"))
    }

    private fun assertRejected(reason: String, vararg companies: Pair<String, List<String>>) {
        val yaml = "companies:\n" + companies.joinToString("") { (name, tickers) ->
            "  - name: $name\n    securities:\n" + tickers.joinToString("") { "      - ticker: $it\n" }
        }
        contextWith(ByteArrayResource(yaml.toByteArray())).run { context ->
            assertThat(context.startupFailure).hasStackTraceContaining(reason)
        }
    }

    private fun contextWith(yaml: Resource) = ApplicationContextRunner()
        .withInitializer { context ->
            YamlPropertySourceLoader().load("companies", yaml).forEach(context.environment.propertySources::addLast)
        }
        .withConfiguration(
            AutoConfigurations.of(
                ConfigurationPropertiesAutoConfiguration::class.java,
                ValidationAutoConfiguration::class.java,
            )
        )
        .withUserConfiguration(CompaniesConfig::class.java)
}
