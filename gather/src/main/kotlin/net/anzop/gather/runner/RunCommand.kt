package net.anzop.gather.runner

sealed interface RunCommand
data object FetchMarketDataAndProcessIndex : RunCommand
data object RedoIndex : RunCommand
