"""One-shot broadcasts. Each driver publishes fresh, already locked inodes.

A shared reader never contends with coordinator admission. Once released a
broadcast stays readable, including for readers delayed before flock(). Only
two files per run survive exit. An open descriptor pins its own generation.
"""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import fcntl
import json
import os
import re
import stat
import tempfile
import uuid

from . import workers

_lifetime = ContextVar("driver_lifetime")
# Hold callbacks save from pool threads under the scheduler's batch lock.
_alerts = {}
_CHANGED = object()


@contextmanager
def lifetime():
    with ExitStack() as stack:
        token = _lifetime.set((stack, {}))
        try:
            yield
        finally:
            _lifetime.reset(token)


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Unsafe observation file")
    return True


def begin(path):
    # Fresh runs publish before active.json selects them.
    _, prepared = _lifetime.get()
    return prepared.pop(path, None) or publish(path)


def prepare(path):
    _, prepared = _lifetime.get()
    prepared[path] = publish(path)


def publish(path):
    if (path.parent.is_symlink() or path.parent.parent.is_symlink()
            or not re.fullmatch("[a-f0-9]{16}", path.parent.name)):
        raise ValueError("Unsafe driver directory")
    stack, _ = _lifetime.get()
    generation = uuid.uuid4().hex
    targets = (path.parent / "alert", path.parent / "driver")
    for target in targets:
        regular(target)
    for target in targets:
        file = stack.enter_context(tempfile.NamedTemporaryFile(
            dir=path.parent, delete=False))
        try:
            fcntl.flock(file, fcntl.LOCK_EX)
            file.write(generation.encode())
            file.flush()
            os.replace(file.name, target)
        except BaseException:
            os.unlink(file.name)
            raise
        if target.name == "alert":
            _alerts[path] = (generation, file)
            stack.callback(_alerts.pop, path, None)
    return generation


def failures(state):
    return [key for key, task in state["tasks"].items()
            if task["status"] == "blocked"
            and task.get("failure_kind") not in ("question", "held")]


def actionable(state):
    if state.get("questions"):
        return True
    # Recovery saves the new attempt before resetting prior blocked tasks.
    # Only a failure recorded by this attempt can spend its one-shot alert.
    blocked = set(failures(state))
    if blocked:
        for event in reversed(state.get("scheduler_events", [])):
            if event["attempt"] != state["scheduler_attempt"]:
                break
            if event["event"] == "failure" and event.get("task") in blocked:
                return True
    return False


def saved(path, state):
    entry = _alerts.get(path)
    if entry and state.get("scheduler_attempt") == entry[0] and not entry[1].closed:
        if actionable(state):
            entry[1].close()


def block(file):
    fcntl.flock(file, fcntl.LOCK_SH)


def locked(file):
    try:
        fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False


def reader(path):
    if not regular(path):
        raise FileNotFoundError
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")


def load(path):
    with reader(path) as file:
        return json.load(file, object_pairs_hook=workers._unique)


def selected(directory):
    if directory.is_symlink():
        raise ValueError
    pointer = directory / "active.json"
    if not regular(pointer):
        return None
    token = load(pointer)
    if not re.fullmatch("[0-9a-f]{16}", token):
        raise ValueError
    folder = directory / token
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError
    return folder / "state.json"


def subscribe(stack, path):
    files = {}
    for name in ("driver", "alert"):
        target = path.parent / name
        if regular(target):
            file = stack.enter_context(reader(target))
            generation = file.read(33)
            if not re.fullmatch(b"[0-9a-f]{32}", generation):
                raise ValueError
            files[name] = generation.decode(), file
    if not files:
        return None, None, None
    driver_id, driver = files.get("driver", (None, None))
    alert_id, alert = files.get("alert", (None, None))
    if driver_id != alert_id:
        # A publisher replaces the locked alert before replacing the driver.
        # Never wait on descriptors from two different attempts.
        if alert and (driver or locked(alert)):
            return _CHANGED, driver, alert
        raise ValueError
    return driver_id, driver, alert


def observe(root, directory, *, wait, exit_only=False):
    from . import delegation

    path = selected(directory)
    with ExitStack() as stack:
        generation, driver, alert = subscribe(stack, path) if path else (None, None, None)
        publishing = generation is _CHANGED
        active = locked(alert) if publishing else driver is not None and locked(driver)
        state = load(path) if path else None
        attempt = state.get("scheduler_attempt") if state else None
        if not publishing and active and wait and selected(directory) == path:
            delegation.validate(root, path, state)
            # A pre-resume checkpoint can still describe the previous failure.
            if exit_only:
                block(driver)
            elif generation != attempt or not actionable(state):
                block(alert)
                state = load(path)
                # Process death may close the alert descriptor first.
                if not actionable(state) and locked(driver):
                    block(driver)
            active = locked(driver)
            state = load(path)
        # Driver release can race the first read or the alert wakeup.
        if not publishing and active and not locked(driver):
            active = False
            state = load(path)
        uncertain = bool(path and not generation)
        if not publishing and generation and generation != state.get("scheduler_attempt"):
            # Admission can stop before saving a new attempt. Once its lock
            # is free, a finished checkpoint still describes a settled run.
            events = state.get("scheduler_events")
            uncertain = (active or not state.get("scheduler_attempt") or not events
                         or events[-1]["event"] != "finish")
        data = delegation.view(root, directory, path, state, active, uncertain)
        # Recheck selection after the potentially slow ancestry inspection.
        # Never follow a replacement driver into another blocking wait.
        changed = publishing or selected(directory) != path
        if path and not changed:
            current, _, _ = subscribe(stack, path)
            changed = (current != generation
                       or state.get("scheduler_attempt") not in (attempt, generation))
        if changed:
            data.update(outcome="changed", uncertain=True,
                        next_action="Run or attempt changed. Reconcile assignments and confirm exit before action.")
        return data
