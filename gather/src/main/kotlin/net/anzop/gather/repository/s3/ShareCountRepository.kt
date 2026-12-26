package net.anzop.gather.repository.s3

import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.fasterxml.jackson.module.kotlin.readValue
import net.anzop.gather.config.AwsConfig
import net.anzop.gather.model.ShareCount
import net.anzop.gather.protocol.DatasetRegistry
import org.springframework.stereotype.Repository
import software.amazon.awssdk.services.s3.S3Client
import software.amazon.awssdk.services.s3.model.GetObjectRequest

/** Reads the share counts that Beacons writes to S3 from the newest quarterly balance sheets. */
@Repository
class ShareCountRepository(
    private val awsConfig: AwsConfig,
    private val s3Client: S3Client,
) {
    fun sharesOutstandingByTicker(): Map<String, Double> {
        val request = GetObjectRequest.builder()
            .bucket(awsConfig.s3.dataBucket)
            .key(DatasetRegistry.fileKey(COMPANY_SHARE_COUNTS))
            .build()
        return sharesOutstandingByTicker(s3Client.getObjectAsBytes(request).asUtf8String())
    }

    companion object {
        const val COMPANY_SHARE_COUNTS = "company-share-counts"

        private val mapper = jacksonObjectMapper().findAndRegisterModules()

        fun sharesOutstandingByTicker(json: String): Map<String, Double> =
            mapper.readValue<List<ShareCount>>(json)
                .associate { it.ticker to it.commonStockSharesOutstanding }
    }
}
