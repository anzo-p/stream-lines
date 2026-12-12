package net.anzop.gather.repository.dynamodb

import java.time.LocalDate
import net.anzop.gather.config.AwsConfig
import net.anzop.gather.model.IndexMember
import net.anzop.gather.model.MutableIndexMembers
import net.anzop.gather.model.PrevDayData
import net.anzop.gather.model.marketData.IndexSeries
import org.springframework.stereotype.Repository
import software.amazon.awssdk.services.dynamodb.DynamoDbClient
import software.amazon.awssdk.services.dynamodb.model.AttributeValue

@Repository
class IndexMemberRepository(
    awsConfig: AwsConfig,
    dynamoDbClient: DynamoDbClient,
) : DynamoDbCore(awsConfig, dynamoDbClient) {

    fun storeMemberSecurities(series: IndexSeries, securities: MutableIndexMembers) =
        saveItem(
            mapOf(
                "pk" to "memberSecurity".toAttrib(),
                "sk" to "measurement#${series.code}".toAttrib(),
                "memberSecurities" to securities.toAttrib()
            )
        )

    fun getMemberSecurities(series: IndexSeries): MutableIndexMembers {
        val key = mapOf(
            "pk" to "memberSecurity".toAttrib(),
            "sk" to "measurement#${series.code}".toAttrib(),
        )
        return getItem(key)
            ?.let { parseMemberSecurities(it) }
            ?: mutableMapOf()
    }

    fun deleteMemberSecurities(series: IndexSeries) =
        deleteItem(
            mapOf(
                "pk" to "memberSecurity".toAttrib(),
                "sk" to "measurement#${series.code}".toAttrib(),
            )
        )

    private fun IndexMember.toAttrib(): AttributeValue =
        AttributeValue.builder().m(
            mapOf(
                "ticker" to this.ticker.toAttrib(),
                "measurement" to this.series.code.toAttrib(),
                "indexValueWhenIntroduced" to this.indexValueWhenIntroduced.toAttrib(),
                "introductionPrice" to this.introductionPrice.toAttrib(),
            ) + listOfNotNull(
                this.prevDayData?.let { prevDay ->
                    "prevDayData" to AttributeValue.builder().m(
                        mapOf(
                            "date" to prevDay.date.toAttrib(),
                            "avgPrice" to prevDay.avgPrice.toAttrib()
                        )
                    ).build()
                }
            )
        ).build()

    private fun MutableIndexMembers.toAttrib(): AttributeValue =
        AttributeValue.builder().m(
            this.mapValues { it.value.toAttrib() }
        ).build()

    private fun parseMemberSecurities(attribs: AttribMap): MutableIndexMembers =
        convertAttributeValueMap(
            attribs["memberSecurities"].toMapOrDefault(),
            ::attribToMemberSecurity
        )
            .filterValues { it != null }
            .mapValues { it.value!! }
            .toMutableMap()

    private fun attribToMemberSecurity(attribs: AttribMap): IndexMember {
        val prevDayData = attribs["prevDayData"]?.m()?.let {
            PrevDayData(
                date = LocalDate.parse(it["date"].toStringOrDefault()),
                avgPrice = it["avgPrice"].toDoubleOrDefault()
            )
        }

        return IndexMember(
            ticker = attribs["ticker"].toStringOrDefault(),
            series = IndexSeries.fromCode(attribs["measurement"].toStringOrDefault()),
            indexValueWhenIntroduced = attribs["indexValueWhenIntroduced"].toDoubleOrDefault(),
            introductionPrice = attribs["introductionPrice"].toDoubleOrDefault(),
            prevDayData = prevDayData
        )
    }
}
