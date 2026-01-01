"""One coordinator owns admissions and publication. Only checks run off-thread
for the single promotion slot, using a snapshot of the accepted combination.
"""
from concurrent.futures import FIRST_COMPLETED, wait
from pathlib import Path
import subprocess

from . import engine as e, timeline, workers


def prepare(batch, root, runner, spec, snapshot, path, task):
    key = task["id"]
    result = snapshot["tasks"][key]
    with batch.task(key):
        if result["status"] == "recheck":
            return e.confirm_existing(root, runner, spec, snapshot, path, task)
        with e.active(Path(result["folder"]), "integration"):
            return e.integrate(root, runner, spec, snapshot, path, task)


def publish(root, path, state, key, job, held):
    result = state["tasks"][key]
    try:
        checked = job.result()
    except workers.Held:
        timeline.emit(state, "deferred", key)
    except e.StaleTask as exc:
        result.update(status="retry", finding=str(exc))
        timeline.emit(state, "retry", key, stage="coding")
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        recheck = result["status"] == "recheck"
        stage = "recheck" if recheck else "integration"
        step = stage
        if isinstance(exc, e.CandidateFailure) or (recheck and not isinstance(exc, e.ReadinessFailure)):
            step = "coding"
        if isinstance(exc, e.CheckTimeout):
            if result.get("timeout_base") == state["tip"]:
                step = "coding"
            result["timeout_base"] = state["tip"]
        kind = ("readiness" if isinstance(exc, e.ReadinessFailure) else
                "defect" if isinstance(exc, e.CandidateFailure) else "infrastructure")
        result.update(status="blocked", step=step, finding=f"{stage.capitalize()}: {exc}",
                      failure_kind=kind)
        timeline.emit(state, "failure", key, stage=stage, kind=kind)
        e.record(state, path, f"{key} {stage} blocked: {exc}")
        return
    else:
        if held:
            # Leave the reviewed bundle or recheck intact for fresh validation.
            timeline.emit(state, "deferred", key)
        elif "tip" in checked:
            state["pending"] = checked
            timeline.emit(state, "publication_pending", key, candidate=checked["tip"])
            e.save(path, state)
            e.recover(root, path, state, checked=True)
            return
        else:
            e.recover(root, path, state)
            result.update(status="integrated", **checked)
            for field in ("step", "failure_kind", "finding"):
                result.pop(field, None)
            timeline.emit(state, "integrated", key)
            e.record(state, path, "Confirmed " + key + " at " + state["tip"][:10])
            return
    e.save(path, state)


def run(root, runner, spec, state, path, schedule):
    batch = e.question_batch(state, path)
    limit = state["options"]["pairs"]
    tasks = state["tasks"]
    jobs = {}
    writer = None
    pause = path.parent / "pause"
    # Preserve FIFO eligibility across gaps. Plan order breaks simultaneous ties.
    order = {row["task"]: row["seq"] for row in state["scheduler_events"]
             if row["event"] == "eligible"}
    with e.worker_pool(limit + 1, batch) as pool:
        while True:
            with batch.lock:
                for job in list(jobs):
                    if not job.done():
                        continue
                    key = jobs.pop(job)
                    if job is writer:
                        writer = None
                        publish(root, path, state, key, job, batch.held)
                    else:
                        e.collect(state, path, key, job)

                if not batch.held and not pause.exists():
                    done = {k for k, r in tasks.items() if r["status"] == "integrated"}
                    if all(t["id"] in done for t in schedule):
                        break
                    possible = []
                    for task in schedule:
                        key = task["id"]
                        if (key in done or key in jobs.values() or not set(task["after"]) <= done
                                or tasks.get(key, {}).get("status") == "blocked"):
                            continue
                        if key not in order:
                            timeline.emit(state, "eligible", key)
                            order[key] = state["scheduler_events"][-1]["seq"]
                        possible.append(task)
                    for task in sorted(possible, key=lambda t: order[t["id"]]):
                        if pause.exists():
                            break
                        key = task["id"]
                        status = tasks.get(key, {}).get("status")
                        if status in ("reviewed", "recheck"):
                            if writer is not None:
                                continue
                            timeline.emit(state, "integrating", key, stage=status)
                            e.save(path, state)
                            snapshot = dict(state, tasks={k: r.copy() for k, r in tasks.items()})
                            writer = pool.submit(prepare, batch, root, runner, spec, snapshot, path, task)
                            jobs[writer] = key
                        elif status in (None, "running", "retry") and len(jobs) - int(writer is not None) < limit:
                            job = e.admit(root, runner, spec, state, path, task, pool, batch)
                            if job:
                                jobs[job] = key
                if not jobs:
                    if batch.held:
                        state["phase"] = "blocked"
                        message = e.hold_action(state)
                    elif pause.exists():
                        state["phase"] = "paused"
                        timeline.emit(state, "pause")
                        message = "Paused after draining active work."
                    else:
                        state["phase"] = "blocked"
                        message = "Blocked. Inspect status and logs before resuming."
                    timeline.emit(state, "finish", phase=state["phase"])
                    e.record(state, path, message)
                    return 2
            wait(jobs, return_when=FIRST_COMPLETED)
    return e.finish(root, runner, spec, state, path)
