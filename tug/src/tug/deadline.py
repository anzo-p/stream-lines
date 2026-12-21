from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from queue import Empty, SimpleQueue
from threading import BoundedSemaphore
from time import monotonic
from typing import Any, Generic, TypeVar

from .conversation import patience_seconds
from .invocation import Invocation

_Result = TypeVar("_Result")


REQUEST_TIMEOUT = patience_seconds("tug")
QUESTION_HELPER_TIMEOUT = patience_seconds("questionHelper")


class RequestDeadlineExceeded(Exception):
    pass


class RequestStopped(Exception):
    """The request ended before its answer, so the work on it stops too."""


def require_time_remaining(deadline: float) -> None:
    if monotonic() >= deadline:
        raise RequestDeadlineExceeded


class RunningAnswer(Generic[_Result]):
    def __init__(
        self, future: Future[_Result], updates: SimpleQueue[str | None], deadline: float
    ) -> None:
        self._future = future
        self._updates = updates
        self._deadline = deadline
        future.add_done_callback(lambda _: updates.put(None))

    def progress(self) -> Iterator[str]:
        """Yields updates until the answer is ready."""
        while True:
            try:
                update = self._updates.get(timeout=max(0, self._deadline - monotonic()))
            except Empty:
                self._future.cancel()
                raise RequestDeadlineExceeded from None
            if update is None:
                return
            yield update

    def result(self) -> _Result:
        require_time_remaining(self._deadline)
        return self._future.result()


class AnswerWorkers:
    def __init__(self, max_workers: int) -> None:
        self._executor = ThreadPoolExecutor(max_workers=max_workers)
        self._slots = BoundedSemaphore(max_workers)
        self._unfinished: set[Future[Any]] = set()

    @property
    def busy(self) -> bool:
        return bool(self._unfinished)

    def start(
        self,
        answer: Callable[[str, float, Invocation], _Result],
        prompt: str,
        deadline: float,
        invocation: Invocation,
    ) -> RunningAnswer[_Result]:
        if not self._slots.acquire(timeout=max(0, deadline - monotonic())):
            raise RequestDeadlineExceeded
        updates: SimpleQueue[str | None] = SimpleQueue()
        invocation.report_progress = updates.put
        try:
            future = self._executor.submit(answer, prompt, deadline, invocation)
        except BaseException:
            self._slots.release()
            raise

        self._unfinished.add(future)
        future.add_done_callback(self._unfinished.discard)
        # A running SDK call may outlive the response. Hold its slot until cleanup finishes.
        future.add_done_callback(lambda _: self._slots.release())
        return RunningAnswer(future, updates, deadline)
