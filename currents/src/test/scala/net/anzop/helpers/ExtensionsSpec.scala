package net.anzop.helpers

import net.anzop.helpers.Extensions.EnvOps
import org.scalatest.flatspec.AnyFlatSpec
import org.scalatest.matchers.should.Matchers

class ExtensionsSpec extends AnyFlatSpec with Matchers {

  "getNonEmpty" should "leave out missing and empty values" in {
    val env = Map("set" -> "value", "empty" -> "")

    env.getNonEmpty("set") should be(Some("value"))
    env.getNonEmpty("empty") should be(None)
    env.getNonEmpty("missing") should be(None)
  }
}
