package net.anzop.gather.config

import net.anzop.gather.helpers.jakarta.UniqueCompany
import net.anzop.gather.helpers.jakarta.UniqueSymbols
import net.anzop.gather.model.Company
import net.anzop.gather.model.PriceCorrection
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.stereotype.Component
import org.springframework.validation.annotation.Validated

/** The contents of protocol/companies.yaml, which the build copies to the classpath. */
@Component
@Suppress("ConfigurationProperties") // the keys are top-level, so there is no prefix
@ConfigurationProperties
@Validated
@UniqueSymbols
@UniqueCompany
class CompaniesConfig {
    var companies: List<Company> = emptyList()
    var priceCorrections: List<PriceCorrection> = emptyList()
}
