package net.anzop.gather.helpers.jakarta

import jakarta.validation.ConstraintValidator
import jakarta.validation.ConstraintValidatorContext
import net.anzop.gather.config.CompaniesConfig

class UniqueCompanyValidator : ConstraintValidator<UniqueCompany, CompaniesConfig> {
    override fun isValid(config: CompaniesConfig, context: ConstraintValidatorContext): Boolean {
        val companySeries = mutableMapOf<String, MutableSet<String?>>()
        val duplicates = mutableSetOf<String>()

        config.companies.forEach { company ->
            if (company.name in companySeries) {
                duplicates.add(company.name)
            }
            val series = companySeries.getOrPut(company.name) { mutableSetOf() }
            company.securities.forEach { security ->
                if (series.isNotEmpty() && security.series == null) {
                    duplicates.add("${company.name} (Series: null)")
                } else if (!series.add(security.series)) {
                    duplicates.add("${company.name} (Series: ${series})")
                }
            }
        }

        return if (duplicates.isNotEmpty()) {
            context.disableDefaultConstraintViolation()
            context.buildConstraintViolationWithTemplate(
                "Invalid series makes duplicate company: ${duplicates.joinToString(", ")}"
            ).addConstraintViolation()
            false
        } else {
            true
        }
    }
}
