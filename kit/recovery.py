"""Bounded local remedies share the worker hold barrier and durable timeline."""
from . import workers


def check_barrier(batch):
    if batch.held:
        raise workers.Held("Retry deferred pending an owner answer.")
    if batch.cancelled:
        raise InterruptedError("Batch interrupted")


def completed(step, outcome):
    cause, remedy = {
        "setup": ("exit_75", "probe_then_setup"),
        "fetch": ("eagain", "verify_then_fetch"),
    }[step]
    # A later hold can prevent the next launch, but cannot undo this outcome.
    workers.trace("infra_retry", step=step, cause=cause, remedy=remedy, outcome=outcome)
