package net.anzop.helpers

object Extensions {
  implicit class EnvOps(env: Map[String, String]) {

    def getOrThrow(key: String, errMsg: String): String = {
      env.getOrElse(key, throw new IllegalArgumentException(errMsg))
    }

    def getNonEmpty(key: String): Option[String] =
      env.get(key).filter(_.nonEmpty)
  }
}
