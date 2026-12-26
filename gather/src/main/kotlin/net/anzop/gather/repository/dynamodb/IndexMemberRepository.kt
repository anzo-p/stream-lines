package net.anzop.gather.repository.dynamodb

import java.time.LocalDate
import net.anzop.gather.config.AwsConfig
import net.anzop.gather.model.IndexMember
import net.anzop.gather.model.MutableIndexMembers
import net.anzop.gather.model.PrevDayData
import net.anzop.gather.model.marketData.IndexSession
import org.springframework.stereotype.Repository
import software.amazon.awssdk.services.dynamodb.DynamoDbClient
import software.amazon.awssdk.services.dynamodb.model.AttributeValue

@Repository
class IndexMemberRepository(
    awsConfig: AwsConfig,
    dynamoDbClient: DynamoDbClient,
) : DynamoDbCore(awsConfig, dynamoDbClient) {

    fun storeMemberSecurities(session: IndexSession, securities: MutableIndexMembers) =
        saveItem(
            mapOf(
                "pk" to "memberSecurity".toAttrib(),
                "sk" to "measurement#${session.code}".toAttrib(),
                "memberSecurities" to securities.toAttrib()
            )
        )

    fun getMemberSecurities(session: IndexSession): MutableIndexMembers {
        val key = mapOf(
            "pk" to "memberSecurity".toAttrib(),
            "sk" to "measurement#${session.code}".toAttrib(),
        )
        return getItem(key)
            ?.let { parseMemberSecurities(it) }
            ?: mutableMapOf()
    }

    fun deleteMemberSecurities(session: IndexSession) =
        deleteItem(
            mapOf(
                "pk" to "memberSecurity".toAttrib(),
                "sk" to "measurement#${session.code}".toAttrib(),
            )
        )

    private fun IndexMember.toAttrib(): AttributeValue =
        AttributeValue.builder().m(
            mapOf(
                "ticker" to this.ticker.toAttrib(),
                "measurement" to this.session.code.toAttrib(),
                "indexValueWhenIntroduced" to this.indexValueWhenIntroduced.toAttrib(),
                "introductionClose" to this.introductionClose.toAttrib(),
            ) + listOfNotNull(
                this.prevDayData?.let { prevDay ->
                    "prevDayData" to AttributeValue.builder().m(
                        mapOf(
                            "date" to prevDay.date.toAttrib(),
                            "closePrice" to prevDay.closePrice.toAttrib()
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
                closePrice = it["closePrice"].toDoubleOrDefault()
            )
        }

        return IndexMember(
            ticker = attribs["ticker"].toStringOrDefault(),
            session = IndexSession.fromCode(attribs["measurement"].toStringOrDefault()),
            indexValueWhenIntroduced = attribs["indexValueWhenIntroduced"].toDoubleOrDefault(),
            introductionClose = attribs["introductionClose"].toDoubleOrDefault(),
            prevDayData = prevDayData
        )
    }
}
