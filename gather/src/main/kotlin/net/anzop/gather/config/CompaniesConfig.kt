package net.anzop.gather.config

import net.anzop.gather.helpers.jakarta.UniqueCompany
import net.anzop.gather.helpers.jakarta.UniqueSymbols
import net.anzop.gather.model.Company
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.stereotype.Component
import org.springframework.validation.annotation.Validated

/** The companies in protocol/companies.yaml, which the build copies to the classpath. */
@Component
@Suppress("ConfigurationProperties") // companies is a top-level key, so there is no prefix
@ConfigurationProperties
@Validated
@UniqueSymbols
@UniqueCompany
class CompaniesConfig {
    var companies: List<Company> = emptyList()
}
