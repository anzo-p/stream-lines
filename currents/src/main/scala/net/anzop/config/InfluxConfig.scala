package net.anzop.config

import net.anzop.helpers.Extensions.EnvOps
import software.amazon.awssdk.services.ssm.SsmClient
import software.amazon.awssdk.services.ssm.model.GetParameterRequest

import java.net.URL

case class InfluxConfig(
    sourceUrl: URL,
    sinkUrl: URL,
    org: String,
    readWriteToken: String,
    bucket: String,
    consumedMeasure: String
  ) extends Serializable

object InfluxConfig {

  private def getParameter(name: String): String = {
    val request = GetParameterRequest
      .builder()
      .name(name)
      .withDecryption(true)
      .build()

    SsmClient
      .create()
      .getParameter(request)
      .parameter()
      .value()
  }

  val values: InfluxConfig = {
    val baseUrl = sys.env.getOrThrow("INFLUXDB_URL", "INFLUXDB_URL is not set")
    val org     = sys.env.getOrThrow("INFLUXDB_ORG", "INFLUXDB_ORG is not set")

    InfluxConfig(
      sourceUrl = new URL(baseUrl),
      sinkUrl   = new URL(s"$baseUrl/api/v2/write?org=$org"),
      org       = org,
      readWriteToken = sys
        .env
        .getNonEmpty("INFLUXDB_TOKEN")
        .getOrElse(getParameter("/prod/influxdb/market-data-historical/read-write")),
      bucket = sys
        .env
        .getOrThrow("INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL", "INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL is not set"),
      consumedMeasure = sys
        .env
        .getOrThrow("INFLUXDB_CONSUME_MEASURE", "INFLUXDB_CONSUME_MEASURE is not set")
    )
  }
}
