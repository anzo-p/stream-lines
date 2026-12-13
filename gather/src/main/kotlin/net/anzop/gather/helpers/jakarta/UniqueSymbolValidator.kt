package net.anzop.gather.helpers.jakarta

import jakarta.validation.ConstraintValidator
import jakarta.validation.ConstraintValidatorContext
import net.anzop.gather.config.CompaniesConfig

class UniqueSymbolValidator : ConstraintValidator<UniqueSymbols, CompaniesConfig> {
    override fun isValid(config: CompaniesConfig, context: ConstraintValidatorContext): Boolean {
        val symbols = mutableSetOf<String>()
        val duplicates = mutableSetOf<String>()

        config.companies.flatMap { it.securities }.forEach {
            if (!symbols.add(it.ticker)) {
                duplicates.add(it.ticker)
            }
        }

        return if (duplicates.isNotEmpty()) {
            context.disableDefaultConstraintViolation()
            context.buildConstraintViolationWithTemplate("Duplicate symbols: $duplicates").addConstraintViolation()
            false
        } else {
            true
        }
    }
}
