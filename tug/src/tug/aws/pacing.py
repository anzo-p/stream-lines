from threading import Lock
from time import monotonic

CALLS_WITHOUT_WAITING = 5


class CallPacer:
    """Holds calls to a steady rate, after a few that may go at once.

    Time spent on anything else between the calls counts as waiting."""

    def __init__(self, calls_per_minute: float) -> None:
        self._interval = 60 / calls_per_minute
        self._lock = Lock()
        self._next_turn = 0.0

    def reserve(self) -> float:
        """Books the next call, and returns how many seconds to wait before making it."""
        with self._lock:
            now = monotonic()
            turn = max(now, self._next_turn)
            self._next_turn = turn + self._interval
            return max(0.0, turn - now - (CALLS_WITHOUT_WAITING - 1) * self._interval)
