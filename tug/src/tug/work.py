"""The work on requests: the workers that answer, and the answers that a stop can reach."""

from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from queue import Empty, SimpleQueue
from threading import BoundedSemaphore, Lock
from typing import Any, Generic, NamedTuple, TypeVar

from .invocation import Invocation, RequestDeadlineExceeded

_Result = TypeVar("_Result")


class Update(NamedTuple):
    """An event of protocol/conversations/reply-stream.v1.schema.json that the work reports
    before its answer."""

    event: str
    data: dict[str, str]


class RunningAnswer(Generic[_Result]):
    def __init__(
        self, future: Future[_Result], updates: SimpleQueue[Update | None], invocation: Invocation
    ) -> None:
        self._future = future
        self._updates = updates
        self._invocation = invocation
        future.add_done_callback(lambda _: updates.put(None))

    def updates(self) -> Iterator[Update]:
        """Yields updates until the answer is ready."""
        while True:
            try:
                update = self._updates.get(timeout=max(0, self._invocation.seconds_left()))
            except Empty:
                self._future.cancel()
                raise RequestDeadlineExceeded from None
            if update is None:
                return
            yield update

    def result(self) -> _Result:
        if self._invocation.seconds_left() <= 0:
            raise RequestDeadlineExceeded
        return self._future.result()


class StoppableAnswers:
    """The answers in progress, by the ID of the question that each answers, for a stop to reach."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._by_id: dict[str, Invocation] = {}

    def add(self, question_id: str | None, invocation: Invocation) -> None:
        if question_id is not None:
            with self._lock:
                self._by_id[question_id] = invocation

    def discard(self, question_id: str | None, invocation: Invocation) -> None:
        with self._lock:
            if question_id is not None and self._by_id.get(question_id) is invocation:
                del self._by_id[question_id]

    def stop(self, question_id: str) -> bool:
        """Whether an answer to the question was in progress. Its work stops at its next step."""
        with self._lock:
            invocation = self._by_id.get(question_id)
        if invocation is None:
            return False
        invocation.stop()
        return True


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
        answer: Callable[[str, Invocation], _Result],
        prompt: str,
        invocation: Invocation,
    ) -> RunningAnswer[_Result]:
        if not self._slots.acquire(timeout=max(0, invocation.seconds_left())):
            raise RequestDeadlineExceeded
        updates: SimpleQueue[Update | None] = SimpleQueue()
        invocation.report_progress = lambda message: updates.put(
            Update("progress", {"message": message})
        )
        invocation.report_guidance = lambda guidance: updates.put(
            Update("guidance", {"guidance": guidance})
        )
        try:
            future = self._executor.submit(answer, prompt, invocation)
        except BaseException:
            self._slots.release()
            raise

        self._unfinished.add(future)
        future.add_done_callback(self._unfinished.discard)
        # A running SDK call may outlive the response. Hold its slot until cleanup finishes.
        future.add_done_callback(lambda _: self._slots.release())
        return RunningAnswer(future, updates, invocation)
