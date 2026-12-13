package net.anzop.gather.dto.bars

import jakarta.validation.constraints.NotNull
import jakarta.validation.constraints.Positive
import java.time.OffsetDateTime
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import net.anzop.gather.dto.serdes.OffsetDateTimeSerializer
import net.anzop.gather.helpers.date.nyseTradingHours
import net.anzop.gather.helpers.jakarta.validate
import net.anzop.gather.model.Company
import net.anzop.gather.model.Security
import net.anzop.gather.model.marketData.BarData
import org.springframework.validation.annotation.Validated

@Serializable
@Validated
data class BarDataDto(

    @SerialName("c")
    @field:Positive(message = "must be positive")
    val closingPrice: Double,

    @SerialName("h")
    @field:Positive(message = "must be positive")
    val highPrice: Double,

    @SerialName("l")
    @field:Positive(message = "must be positive")
    val lowPrice: Double,

    @SerialName("o")
    @field:Positive(message = "must be positive")
    val openingPrice: Double,

    @SerialName("t")
    @Serializable(with = OffsetDateTimeSerializer::class)
    @field:NotNull(message = "cannot be null")
    val marketTimestamp: OffsetDateTime,

    @SerialName("v")
    @field:Positive(message = "must be positive")
    val volume: Long,

    @SerialName("vw")
    @field:Positive(message = "must be positive")
    val volumeWeightedAvgPrice: Double,

) {
    fun toModel(company: Company, security: Security): BarData {
        validate(this)

        val utcTime = marketTimestamp.toInstant()

        return BarData(
            ticker = security.ticker,
            company = company.name,
            marketTimestamp = utcTime,
            regularTradingHours = nyseTradingHours.isOpenAt(utcTime),
            openingPrice = openingPrice,
            closingPrice = closingPrice,
            highPrice = highPrice,
            lowPrice = lowPrice,
            volumeWeightedAvgPrice = volumeWeightedAvgPrice,
            totalTradingValue = volumeWeightedAvgPrice * volume,
        )
    }
}

@Serializable
@Validated
data class BarsResponse(
    val bars: Map<String, List<BarDataDto>>,

    @SerialName("next_page_token")
    val nextPageToken: String?
)
