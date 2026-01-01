"""FIFO admission for a run's checkouts and coding preparation."""
from collections import deque
from dataclasses import dataclass
import threading
import time

from . import workers


def queued(name, weight):
    """Observation hook for a request that must wait."""


class Cancelled(RuntimeError):
    """The batch stopped before checkout preparation."""


class Budget:
    def __init__(self, limit):
        self.limit = self.available = limit
        self.condition = threading.Condition()
        self.waiters = deque()

    def request(self, name, weight=1):
        if type(weight) is not int or not 1 <= weight <= self.limit:
            raise ValueError("Invalid capacity request")
        return Reservation(self, name, weight)

    def acquire(self, name, weight):
        with self.condition:
            ticket = object()
            self.waiters.append(ticket)
            try:
                waited = 0
                if self.waiters[0] is not ticket or self.available < weight:
                    start = time.monotonic()
                    queued(name, weight)
                    self.condition.wait_for(
                        lambda: self.waiters[0] is ticket and self.available >= weight)
                    waited = time.monotonic() - start
                self.available -= weight
                return waited
            finally:
                # The next ticket may fit immediately, even after cancellation.
                self.waiters.remove(ticket)
                self.condition.notify_all()

    def release(self, weight):
        with self.condition:
            self.available += weight
            self.condition.notify_all()


@dataclass(frozen=True)
class Reservation:
    """Reusable across threads, including the shared one-unit slots handle."""
    budget: Budget
    name: str
    weight: int

    def __enter__(self):
        waited = self.budget.acquire(self.name, self.weight)
        try:
            # Never take the batch lock under the queue condition.
            batch, _ = workers.check_context()
            with batch.lock:
                workers.trace("capacity_wait", seconds=waited)
                if batch.held:
                    raise workers.Held("Launch deferred pending an owner answer.")
                if batch.cancelled:
                    raise Cancelled("Batch interrupted")
        except BaseException:
            self.budget.release(self.weight)
            raise
        return True

    def __exit__(self, *exc):
        self.budget.release(self.weight)
