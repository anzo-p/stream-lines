package net.anzop.config

import net.anzop.helpers.MapExtensions.EnvOps
import net.anzop.types.{MarketDataDeserializer, MarketDataMessage}
import org.apache.flink.streaming.connectors.kinesis.FlinkKinesisConsumer
import org.apache.flink.streaming.connectors.kinesis.config.ConsumerConfigConstants

import java.util.Properties

object KinesisConfig {

  def buildConsumer(): FlinkKinesisConsumer[MarketDataMessage] = {
    val consumerConfig = new Properties()
    consumerConfig.setProperty("aws.region", sys.env.getOrThrow("AWS_REGION", "AWS_REGION is not set"))
    consumerConfig.setProperty(
      ConsumerConfigConstants.STREAM_INITIAL_POSITION,
      // Redo all for now, as default retain of 1 day means max 8 hours of today, incl extended hours.
      // Will become the same windows and thus records downstream, naturally mergeable to persistence.
      ConsumerConfigConstants.InitialPosition.TRIM_HORIZON.name()
    )

    new FlinkKinesisConsumer[MarketDataMessage](
      sys.env.getOrThrow("KINESIS_UPSTREAM_NAME", "KINESIS_UPSTREAM_NAME is not set"),
      new MarketDataDeserializer(),
      consumerConfig
    )
  }
}
