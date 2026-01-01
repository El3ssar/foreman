"""One scheduling budget and one evidence namespace per approved run."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import uuid

from . import capacity, plan, projection, recovery, workers


def source_files(root, *, top=True):
    for p in sorted(root.iterdir()):
        if top and p.name == ".git":
            continue
        if p.is_symlink():
            raise ValueError("unclosed symlink")
        if p.is_dir():
            yield p, None
            yield from source_files(p, top=False)
        elif p.is_file():
            yield p, digest(p)
        else:
            raise ValueError("non-file input")


def inputs(cwd, argv, name, sha, timeout):
    """Only frozen declarations of complete file inputs qualify."""
    try:
        declaration = cwd / ".milestone/closed-inputs.json"
        if declaration.is_symlink() or not declaration.is_file():
            return None
        # A preceding serial command can create ignored files. Only the
        # declaration in the approved tree can authorize closed inputs.
        raw = declaration.read_bytes()
        committed = subprocess.check_output(
            ["git", "show", sha + ":.milestone/closed-inputs.json"],
            cwd=cwd, stderr=subprocess.DEVNULL)
        if raw != committed:
            return None
        files = workers._object(raw)[name]
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            return None
        paths = [Path(f) for f in [argv[0], *files]]
        if any(not p.is_absolute() or not p.is_file() for p in paths):
            return None
        dependencies = [(str(p.resolve(strict=True)), p.stat().st_mode, digest(p)) for p in paths]
        source = [(str(p.relative_to(cwd)), p.stat().st_mode, content)
                  for p, content in source_files(cwd)]
        data = [name, sha, source, argv, timeout, dependencies, sorted(os.environ.items()), list(os.uname())]
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError):
        return None


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Runner:
    def __init__(self, directory, spec, *, fresh=False, base=None):
        self.base = base
        self.fresh = fresh
        self.directory = directory
        self.spec = spec
        self.policy = spec["execution"]
        self.limit = self.policy["parallel"]
        self.budget = capacity.Budget(self.limit)
        self.slots = self.budget.request("preparation")
        self.serial = threading.Lock()
        self.locks = {name: threading.Lock() for name in self.policy["reusable"]}

    def prepare(self, cwd, folder, timeout, *, temporary=None, coding=False):
        """Prepare one disposable checkout without changing its candidate tree."""
        from . import engine
        ready = self.spec.get("readiness")
        if not ready:
            return set()
        stage = "probe"
        log = None
        retrying = False

        def run(name):
            nonlocal stage, log
            stage = name
            key = "setup" if name == "setup" else "probe"
            engine.bound_inputs(cwd, self.spec, self.base)
            tag = "readiness-" + name + "-" + uuid.uuid4().hex
            log = folder / (tag + ".log")
            with engine.active(folder, "readiness " + name, tag):
                rc = engine.execute(cwd, ready[key], log, timeout,
                                    temporary=temporary, preparation=True)
            engine.bound_inputs(cwd, self.spec, self.base)
            if (engine.head(cwd) != head or engine.git(cwd, "write-tree") != tree
                    or engine.git(cwd, "diff", "--name-only", "-z")
                    or engine.git(cwd, "ls-files", "--others", "--exclude-standard", "-z")):
                raise engine.Stop("Preparation must leave only ignored outputs")
            if rc < 0:
                raise InterruptedError(f"terminated by signal {-rc}")
            return rc

        try:
            head = engine.head(cwd)
            tree = engine.git(cwd, "write-tree")
            rc = run("probe")
            if rc and "setup" in ready:
                rc = run("setup")
                if not rc:
                    rc = run("reprobe")
                elif rc == 75 and ready.get("retry_setup") is True:
                    retrying = True
                    rc = run("retry-probe")
                    if rc:
                        rc = run("setup")
                        if not rc:
                            rc = run("reprobe")
            if rc:
                raise engine.Stop(f"exit {rc}")
            if retrying:
                retrying = False
                recovery.completed("setup", "recovered")
            if not coding:
                return set()
            outputs = engine.git(cwd, "ls-files", "--others", "--ignored",
                                 "--directory", "--exclude-standard", "-z")
            return {path.rstrip("/") for path in outputs.split("\0") if path}
        except (engine.Stop, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            detail = f"timed out after {timeout}s" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
            prefix = ""
            if retrying and not isinstance(exc, InterruptedError):
                recovery.completed("setup", "exhausted")
                prefix = "Setup exit 75. Automatic retry exhausted. "
            raise engine.ReadinessFailure(
                f"{prefix}Readiness {stage} failed ({detail}). Required probe {ready['probe']}. "
                f"{ready['remedy']}. Resume with milestone resume. Log: {log}"
            ) from exc

    def check(self, source, sha, names, folder, timeout):
        from . import engine
        folder.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        stage = ("task checks" if folder.name == "checks" else
                 "integration checks" if folder.parent.name == "integration" else
                 "final checks" if folder.name.startswith("audit-") else "recheck")
        workers.admission("checks_queued", stage=stage, head=sha)
        try:
            self.schedule(source, sha, names, folder, timeout)
        finally:
            engine.telemetry(folder / f"elapsed-{uuid.uuid4().hex}.json",
                             dict(stage=stage, **workers.correlation(), seconds=round(time.monotonic() - start, 3)))

    def schedule(self, source, sha, names, folder, timeout):
        from . import engine
        serial, independent = [], []
        for name in dict.fromkeys(names):
            (independent if name in self.policy["independent"] else serial).append(name)
        overlap = bool(serial and independent and self.policy.get("weights"))
        if serial and not overlap:
            with self.serial:
                self.group(source, sha, serial, folder, timeout, False)
        if not independent:
            return

        batch, key = workers.check_context()
        # A serial group waiting on another pair's lock must not occupy an
        # independent worker or reserve any of the common budget.
        size = min(self.limit, len(independent)) + (1 if overlap else 0)
        with engine.worker_pool(size, batch) as pool:
            groups = [(serial, False)] if overlap else []
            groups.extend(([name], True) for name in independent)
            jobs = [pool.submit(self.dispatch, batch, key, source, sha, names,
                                folder, timeout, isolated) for names, isolated in groups]
            concurrent_errors = []
            for job in jobs:
                try:
                    job.result()
                except (RuntimeError, ValueError, OSError) as exc:
                    concurrent_errors.append(exc)
            if concurrent_errors:
                # A deferred launch cannot erase a sibling's known defect.
                def priority(error):
                    if isinstance(error, engine.CandidateFailure):
                        return 0
                    if isinstance(error, workers.Held):
                        return 3
                    if isinstance(error, engine.CheckTimeout):
                        return 2
                    return 1
                raise min(concurrent_errors, key=priority)

    def dispatch(self, batch, key, source, sha, names, folder, timeout, independent):
        with batch.task(key), (contextlib.nullcontext() if independent else self.serial):
            self.group(source, sha, names, folder, timeout, independent)

    def group(self, source, sha, names, folder, timeout, independent):
        from . import engine
        weights = self.policy.get("weights")
        reservation = (self.budget.request(names[0], weights.get(names[0], 1))
                       if weights else self.slots)
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(reservation)
            except (workers.Held, capacity.Cancelled) as exc:
                # Preserve deferred or unstarted receipts without cloning.
                held = isinstance(exc, workers.Held)
                event = dict(name=names[0], head=sha, **workers.correlation(),
                             outcome="held" if held else "unstarted", seconds=0,
                             reason="owner answer required" if held else "check did not launch",
                             stage=folder.relative_to(self.directory).as_posix())
                reports = self.directory / "verification"
                engine.telemetry(reports / f"{time.time_ns()}-{uuid.uuid4().hex}.json", event)
                raise
            tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="milestone-"))
            cwd = Path(tmp) / "subject"
            engine.clone(source, cwd, sha)
            self.prepare(cwd, folder, timeout, temporary=cwd.parent if independent else None)
            for name in names:
                with self.locks.get(name, contextlib.nullcontext()):
                    self.one(cwd, sha, name, folder, timeout, independent)

    def previous(self, proof, fingerprint):
        try:
            if proof.is_symlink() or not proof.is_file():
                return None
            item = workers._object(proof.read_text())
            if proof.stem in self.policy.get("sources", {}):
                if (item.pop("seal", None) != projection.fingerprint(item)
                        or proof.lstat().st_nlink != 1 or proof.parent.is_symlink()):
                    return None
                relative = Path(item["log"])
                if relative.is_absolute() or ".." in relative.parts:
                    return None
                projection.ordinary(plan._path(self.directory, item["log"]))
            log = self.directory / item["log"]
            if (log.name == proof.stem + ".log" and not log.is_symlink()
                    and log.resolve().is_relative_to(self.directory.resolve())
                    and log.is_file() and item["digest"] == digest(log)
                    and plan.can_reuse(self.spec, proof.stem,
                                       same_run=item["run"] == self.directory.name,
                                       passed=item["passed"],
                                       equivalent_inputs=item["inputs"] == fingerprint)):
                return item["log"]
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            pass

    def one(self, cwd, sha, name, folder, timeout, independent):
        from . import engine
        sources = self.policy.get("sources", {})
        if name not in sources:
            return self.run_one(cwd, sha, name, folder, timeout, independent)
        if not independent or name not in self.locks or "readiness" in self.spec:
            raise engine.CheckFailure(f"Invalid projection policy for {name}")

        closure = projection.declaration(cwd, sha, self.base, name)
        with tempfile.TemporaryDirectory(prefix="milestone-") as tmp:
            target = Path(tmp) / "subject"
            try:
                initial = projection.project(cwd, sha, sources[name], target)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                raise engine.CheckFailure(f"Missing or unsafe source for {name}") from exc

            def projected_inputs(*, after=False):
                # project() already verified the initial snapshot against the candidate.
                if after:
                    try:
                        if projection.snapshot(target) != initial:
                            raise ValueError("Changed inputs or unexpected output")
                    except (OSError, ValueError) as exc:
                        raise engine.CheckFailure(f"{name} changed its projection") from exc
                    if closure != projection.declaration(cwd, sha, self.base, name):
                        return None
                return projection.inputs(self.directory, self.base, self.policy, name,
                                         initial[0], closure, self.spec["checks"][name], timeout)

            self.run_one(target, sha, name, folder, timeout, independent, projected_inputs)

    def run_one(self, cwd, sha, name, folder, timeout, independent, projected_inputs=None):
        from . import engine
        argv = self.spec["checks"][name]
        proof = self.directory / "passes" / (name + ".json")
        if projected_inputs and proof.parent.is_symlink():
            raise engine.Stop("Unsafe verification evidence directory")
        # A closed check declaration cannot prove external setup effects equivalent.
        reusable = name in self.locks and "readiness" not in self.spec
        final = projected_inputs is not None and folder.name.startswith("audit-")
        before = (projected_inputs() if projected_inputs else
                  inputs(cwd, argv, name, sha, timeout) if reusable else None)
        reason = ("explicit verification" if self.fresh else
                  "final acceptance" if final else
                  "reuse not requested" if name not in self.locks else
                  "prepared environment unverified" if not reusable else
                  "no matching pass" if before else "inputs not closed")
        event = dict(name=name, head=sha, **workers.correlation(), outcome="unstarted", reason=reason,
                     stage=folder.relative_to(self.directory).as_posix())
        start = time.monotonic()
        try:
            if before and not self.fresh and not final and (prior := self.previous(proof, before)):
                workers.admission("check_reused", stage=name, head=sha)
                event.update(outcome="reused", log=prior, reason="matching inputs and passed log")
                return
            proof.unlink(missing_ok=True)
            log = folder / (name + ".log")
            if log.exists() or log.is_symlink():
                log = folder / uuid.uuid4().hex / log.name
                log.parent.mkdir()
            event["log"] = str(log.relative_to(self.directory))
            options = {"temporary": cwd.parent} if independent else {}
            with engine.active(folder, "check " + name, name, event):
                try:
                    engine.execute(cwd, argv, log, timeout, **options)
                except subprocess.TimeoutExpired as exc:
                    raise engine.CheckTimeout(f"Check {name} timed out after {timeout}s") from exc
            if projected_inputs:
                after = projected_inputs(after=True)
            else:
                if engine.head(cwd) != sha:
                    raise engine.CheckFailure(f"{name} moved HEAD")
                engine.clean(cwd, engine.CheckFailure)
                after = inputs(cwd, argv, name, sha, timeout) if before else None
            if before and before == after:
                proof.parent.mkdir(exist_ok=True)
                item = dict(run=self.directory.name, passed=True, inputs=before,
                            log=event["log"], digest=digest(log))
                if projected_inputs:
                    item["seal"] = projection.fingerprint(item)
                    proof.with_suffix(".tmp").unlink(missing_ok=True)
                engine.save(proof, item)
            event["outcome"] = "passed"
        except workers.Held:
            if event.pop("log", None):
                log.unlink(missing_ok=True)
                if log.parent != folder:
                    log.parent.rmdir()
            event.update(outcome="held", reason="owner answer required")
            raise
        finally:
            if event["outcome"] == "unstarted":
                event.update(reason="check did not launch")
                event.pop("log", None)
            event["seconds"] = round(time.monotonic() - start, 3)
            reports = self.directory / "verification"
            engine.telemetry(reports / f"{time.time_ns()}-{uuid.uuid4().hex}.json", event)


def report(directory):
    def records(pattern):
        for path in sorted(directory.glob(pattern)):
            try:
                item = workers._object(path.read_text())
                if type(item.get("seconds")) not in (int, float):
                    continue
                if pattern.startswith("drive-"):
                    if type(item.get("ended")) not in (int, float):
                        continue
                elif not isinstance(item.get("stage"), str):
                    continue
                if pattern.startswith("verification/") and "outcome" not in item:
                    continue
                yield item
            except (OSError, ValueError, RecursionError):
                continue

    checks = list(records("verification/*.json"))
    stages = {}
    for pattern in ("*/elapsed-*.json", "*/*/elapsed-*.json", "*/*/checks/elapsed-*.json"):
        for record in records(pattern):
            step = record["stage"]
            stages[step] = round(stages.get(step, 0) + record["seconds"], 3)
    drives = list(records("drive-*.json"))
    live = sum(row["seconds"] for row in drives)
    gap = drives[-1]["ended"] - drives[0]["ended"] + drives[0]["seconds"] - live if drives else 0
    return dict(checks=checks, stage_seconds=stages, live_seconds=round(live, 3),
                recovery_gap_seconds=round(max(0, gap), 3),
                executed=sum(c["outcome"] in ("passed", "failed") for c in checks),
                reused=sum(c["outcome"] == "reused" for c in checks))
