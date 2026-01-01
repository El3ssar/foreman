"""Append scheduler transitions to the same checkpoint as the decisions."""
import time


def emit(state, event, task=None, **fields):
    if "scheduler_attempt" not in state:
        return
    events = state["scheduler_events"]
    row = dict(seq=events[-1]["seq"] + 1 if events else 1, at=time.time(),
               attempt=state["scheduler_attempt"], event=event, tip=state["tip"])
    if task is not None:
        row["task"] = task
    events.append(dict(row, **fields))


def begin(state, invocation):
    events = state.setdefault("scheduler_events", [])
    state["scheduler_attempt"] = invocation
    if events:
        last = events[-1]
        emit(state, "recovery", previous=last["attempt"],
             interrupted=last["event"] != "finish",
             gap_seconds=max(0, time.time() - last["at"]))
    else:
        previous = state.get("revision", {}).get("old", {})
        emit(state, "begin", **({"previous_run": previous["token"]} if previous else {}))
