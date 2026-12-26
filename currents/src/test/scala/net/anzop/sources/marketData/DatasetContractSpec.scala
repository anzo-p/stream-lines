package net.anzop.sources.marketData

import com.fasterxml.jackson.databind.ObjectMapper
import org.scalatest.flatspec.AnyFlatSpec
import org.scalatest.matchers.should.Matchers

import scala.jdk.CollectionConverters._

// Checks currents' Influx queries against protocol/datasets/datasets.json.
// Its own outputs (trends, drawdowns) are not in the protocol yet, so only reads are checked.
class DatasetContractSpec extends AnyFlatSpec with Matchers {

  // measurement -> Influx field names
  private val protocolFields: Map[String, Set[String]] = {
    val registry = new ObjectMapper().readTree(getClass.getResourceAsStream("/datasets.json"))
    val mappings = registry.get("influxMappings")
    registry
      .get("datasets")
      .elements()
      .asScala
      .filter(_.has("influx"))
      .map { dataset =>
        val influx  = dataset.get("influx")
        val mapping = mappings.get(influx.get("mapping").asText)
        val fields  = mapping.get("fields").elements().asScala.map(_.get("name").asText).toSet
        influx.get("measurement").asText -> fields
      }
      .toMap
  }

  // the deployed value; INFLUXDB_CONSUME_MEASURE, e.g. from currents/.env, overrides it
  private val consumedMeasure =
    sys.env.getOrElse("INFLUXDB_CONSUME_MEASURE", "index-daily-change-regular-hours-cap-weight")

  private val fieldEquals = """r(?:\._field|\["_field"\])\s*==\s*"([^"]+)"""".r
  private val fieldInSet  = """contains\(value:\s*r(?:\._field|\["_field"\]),\s*set:\s*\[([^\]]*)\]""".r
  private val quoted      = """"([^"]+)"""".r

  private def fieldsIn(query: String): Set[String] =
    fieldEquals.findAllMatchIn(query).map(_.group(1)).toSet ++
      fieldInSet.findAllMatchIn(query).flatMap(m => quoted.findAllMatchIn(m.group(1)).map(_.group(1)))

  "The consumed measurement" should "be a dataset in the protocol" in {
    protocolFields.keySet should contain(consumedMeasure)
  }

  "GetIndexData" should "read only fields the protocol maps for the consumed measurement" in {
    val fields = fieldsIn(GetIndexData.query(QueryParams("bucket", consumedMeasure)))
    fields should not be empty
    fields -- protocolFields.getOrElse(consumedMeasure, Set.empty) shouldBe empty
  }
}
