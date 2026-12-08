from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from threading import BoundedSemaphore
from time import monotonic
from typing import TypeVar

from .invocation import Invocation

_Result = TypeVar("_Result")


REQUEST_TIMEOUT = 240


class RequestDeadlineExceeded(Exception):
    pass


def require_time_remaining(deadline: float) -> None:
    if monotonic() >= deadline:
        raise RequestDeadlineExceeded


class AnswerWorkers:
    def __init__(self, max_workers: int) -> None:
        self._executor = ThreadPoolExecutor(max_workers=max_workers)
        self._slots = BoundedSemaphore(max_workers)

    def run(
        self,
        answer: Callable[[str, float, Invocation], _Result],
        prompt: str,
        deadline: float,
        invocation: Invocation,
    ) -> _Result:
        if not self._slots.acquire(timeout=max(0, deadline - monotonic())):
            raise RequestDeadlineExceeded
        try:
            future = self._executor.submit(answer, prompt, deadline, invocation)
        except BaseException:
            self._slots.release()
            raise

        # A running SDK call may outlive the response. Hold its slot until cleanup finishes.
        future.add_done_callback(lambda _: self._slots.release())
        done, _ = wait([future], timeout=max(0, deadline - monotonic()))
        if not done:
            future.cancel()
            raise RequestDeadlineExceeded
        require_time_remaining(deadline)
        return future.result()
