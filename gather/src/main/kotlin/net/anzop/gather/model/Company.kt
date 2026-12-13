package net.anzop.gather.model

data class Company(
    val name: String,
    val securities: List<Security>,
) {
    init {
        require(name.isNotBlank()) { "Company name must not be blank." }
        require(securities.isNotEmpty()) { "$name must have at least one security." }
    }
}

data class Security(
    val ticker: String,
    val series: String? = null,
) {
    init {
        require(ticker.matches(Regex("^[A-Z.]{1,5}\$"))) {
            "Invalid symbol: $ticker. Must have up to 5 uppercase letters. Periods also allowed."
        }
    }
}
