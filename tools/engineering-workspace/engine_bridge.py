"""A narrow demo controller for the existing PostgreSQL workflow CLI.

The journal binds a browser submission to a CLI-created run. It is not a second
orchestration engine. All task, decision, and release states come from the CLI.
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import uuid

from intake import classify, PROFILES, SAFE

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX40 = re.compile(r"[0-9a-f]{40}")
DB = re.compile(r"jdbc:postgresql://127\.0\.0\.1:[0-9]{1,5}/[A-Za-z0-9_]{1,63}")
BINDINGS = {"requirementSha256": "requirement-sha256", "patchSha256": "patch-sha256",
            "candidateSha256": "candidate-sha256", "evidenceSha256": "evidence-sha256",
            "candidateCommit": "commit"}
MAX_RECORDS = 24
MAX_JOURNAL = 128
MAX_OUTPUT = 4 * 1024 * 1024

class Refused(ValueError):
    pass

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

def subset(obj, keys):
    return {k: obj[k] for k in keys if k in obj}

def binding_args(seen):
    if not isinstance(seen, dict) or type(seen.get("planRevision")) is not int or not 1 <= seen["planRevision"] <= 10000:
        raise Refused("A displayed plan revision and exact evidence binding are required.")
    args = ["--plan-revision", str(seen["planRevision"])]
    for key, flag in BINDINGS.items():
        value = seen.get(key)
        pattern = HEX40 if key == "candidateCommit" else HEX64
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise Refused("The displayed candidate binding is incomplete.")
        args += ["--" + flag, value]
    return args

def bound_file(root, path, sha, limit):
    if not isinstance(path, str) or not isinstance(sha, str) or not HEX64.fullmatch(sha):
        raise Refused("The artifact has no valid binding.")
    original = Path(path)
    if not original.is_absolute() or original.is_symlink():
        raise Refused("Artifact path is not a regular run file.")
    p = original.resolve(strict=True)
    if not p.is_relative_to(root.resolve(strict=True)) or not p.is_file() or p.stat().st_size > limit:
        raise Refused("Artifact is outside the run or exceeds its limit.")
    data = p.read_bytes()
    if len(data) > limit or hashlib.sha256(data).hexdigest() != sha:
        raise Refused("Artifact bytes differ from the displayed binding.")
    return data

def public_trace(trace):
    """Allowlist persisted fields; never return task parameters, paths, raw responses or logs."""
    out = subset(trace, ("run", "scenario", "state", "planRevision", "demoMode",
                         "approvalMode", "clarification", "stopRequested"))
    out["binding"] = subset(trace.get("binding") or {}, ("planRevision", "baseCommit", *BINDINGS))
    out["tasks"] = []
    for task in trace.get("tasks", []):
        item = subset(task, ("key", "stage", "status", "kind", "handler", "dependsOn", "usingFallback",
                             "planRevision", "inputSha256", "outputSha256"))
        value = task.get("output") or {}
        if task["key"] in ("requirements", "design"):
            item["details"] = subset(value, ("acceptance", "analysisSource", "normalizedProblem", "intent",
                                              "engineeringContext", "requirementClarity", "answer", "analysisSha256"))
        elif task["key"] == "plan":
            item["details"] = {"tasks": [subset(t, ("id", "title", "stage", "dependsOn", "targetPaths"))
                                           for t in value.get("tasks", [])]}
        elif task["key"] in ("test", "security", "release", "smoke", "impact-check"):
            item["details"] = subset(value, ("caseCount", "passedCount", "verdict", "stages", "receiptSha256",
                                              "evidenceSha256", "candidateCommit", "patchSha256", "match",
                                              "genuinePreEdit", "existingFilesMatch", "newFilesMatch", "restoredCommit", "restoredSmoke", "targetSettled",
                                              "priorService", "smokeSha256"))
        out["tasks"].append(item)
    out["attempts"] = [subset(a, ("key", "attempt", "plan_revision", "handler", "status", "recovered",
                                   "started_at", "finished_at", "millis", "input_sha256", "output_sha256"))
                       for a in trace.get("attempts", [])]
    out["events"] = []
    for event in trace.get("events", []):
        item = subset(event, ("id", "at", "actor", "kind", "from_state", "to_state"))
        detail = event.get("detail")
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except ValueError:
                detail = {}
        if isinstance(detail, dict):
            item["detail"] = subset(detail, ("task", "attempt", "answer", "previous", "planRevision", "fromRevision",
                                              "toRevision", "replanned", "outcome", "role", "decision"))
        out["events"].append(item)
    out["approvals"] = [subset(a, ("role", "approver", "decision", "provenance", "plan_revision", "decided_at",
                                    "requirement_sha256", "patch_sha256", "candidate_sha256", "evidence_sha256", "candidate_commit"))
                        for a in trace.get("approvals", [])]
    out["promotion"] = subset(trace.get("promotion") or {}, ("candidate_commit", "base_commit", "promoted_at", "rolled_back_at"))
    out["rollbacks"] = [subset(x, ("actor", "cause", "from_commit", "to_commit", "at")) for x in trace.get("rollbacks", [])]
    return out

class Workspace:
    def __init__(self, root, home, enable_engine=False):
        self.root = root.resolve(strict=True)
        self.home = home.expanduser().absolute()
        if self.home.exists() and self.home.is_symlink():
            raise Refused("Use a private, real workspace directory.")
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.home = self.home.resolve(strict=True)
        if self.home.is_relative_to(self.root):
            raise Refused("Workspace data must be outside the source checkout.")
        if os.name == "posix" and (self.home.stat().st_uid != os.getuid() or self.home.stat().st_mode & 0o077):
            raise Refused("Workspace directory must be owned by the operator and mode 0700.")
        self.lock = threading.RLock()
        self.busy = None
        self.busy_operation = None
        self.control_generation = 0
        self.enabled = False
        self.java = shutil.which("java")
        self.jar = self.root / "workflow/target/workflow-0.1.0-SNAPSHOT.jar"
        if enable_engine:
            if os.name != "posix" or os.getuid() == 0 or not self.java or not self.jar.is_file():
                raise Refused("Engine mode requires the unprivileged, built Linux worker.")
            import fcntl
            self.file_lock = (self.home / ".worker.lock").open("a")
            try:
                fcntl.flock(self.file_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise Refused("Another workspace owns this data directory.") from exc
            db = os.environ.get("WORKFLOW_DB_URL", "")
            if not DB.fullmatch(db) or os.environ.get("WORKFLOW_DB_USER") != "workflow_runtime":
                raise Refused("Use a dedicated loopback PostgreSQL instance with its restricted runtime role.")
            launcher = Path("/usr/local/libexec/workflow-trusted-launch")
            config = Path("/etc/workflow-trusted-launcher.json")
            if not launcher.is_file() or launcher.stat().st_uid != 0 or launcher.stat().st_mode & 0o022:
                raise Refused("Install the existing trusted verifier launcher first.")
            if not config.is_file() or config.stat().st_uid != 0 or config.stat().st_mode & 0o022:
                raise Refused("Trusted launcher configuration is unavailable.")
            trust = Path(json.loads(config.read_text())["trustRoot"]).resolve(strict=True)
            if trust.stat().st_uid != 0 or trust.stat().st_mode & 0o022:
                raise Refused("Verifier trust root is not operator-controlled.")
            check = subprocess.run(["/usr/bin/sudo", "-n", str(launcher), "check"],
                                   env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            if check.returncode:
                raise Refused("Trusted launcher preflight refused.")
            self.env = {
                "PATH": str(Path(self.java).resolve().parent) + ":/usr/bin:/bin:/opt/maven/bin",
                "JAVA_HOME": str(Path(self.java).resolve().parent.parent),
                "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "WORKFLOW_DB_URL": db,
                "WORKFLOW_DB_USER": "workflow_runtime", "WORKFLOW_DB_PASSWORD": os.environ.get("WORKFLOW_DB_PASSWORD", ""),
                "SPRING_FLYWAY_ENABLED": "false", "WORKFLOW_DEMO_MODE": "true",
                "WORKFLOW_TECHNICAL_REVIEWERS": "codex", "WORKFLOW_OWNERS": "owner",
                "WORKFLOW_VERIFIER_ROOT": str(trust),
                "WORKFLOW_TRUSTED_LAUNCHER": "sudo -n " + str(launcher),
                "WORKFLOW_VERIFIER_TIMEOUT_SECONDS": "900", "WORKFLOW_RUN_DEADLINE_SECONDS": "1200",
                "WORKFLOW_RUN_MAX_ATTEMPTS": "100"
            }
            self.enabled = True

    def location(self, key):
        if not isinstance(key, str) or not UUID.fullmatch(key):
            raise Refused("Invalid workspace submission ID.")
        p = self.home / key
        if p.is_symlink() or not p.is_dir() or p.resolve().parent != self.home:
            raise Refused("Unknown workspace submission.")
        return p

    def load(self, key):
        with self.lock:
            p = self.location(key) / "submission.json"
            if p.is_symlink() or not p.is_file() or p.stat().st_size > 500_000:
                raise Refused("Invalid workspace journal.")
            return json.loads(p.read_bytes())

    def save(self, record):
        with self.lock:
            directory = self.location(record["id"])
            target = directory / "submission.json"
            tmp = directory / ("journal-" + uuid.uuid4().hex + ".tmp")
            try:
                with tmp.open("x", encoding="utf-8") as handle:
                    json.dump(record, handle, ensure_ascii=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, target)
                directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            finally:
                tmp.unlink(missing_ok=True)

    def reserve_control(self, key, action, detail=None):
        with self.lock:
            record = self.load(key)
            journal = record["journal"]
            if len(journal) >= MAX_JOURNAL:
                # A live driver may still complete after a concurrent safe stop.
                oldest = next(i for i, entry in enumerate(journal)
                              if self.busy_operation is None or entry.get("operation") != self.busy_operation)
                journal.pop(oldest)
                record["journalDiscarded"] = record.get("journalDiscarded", 0) + 1
            operation = str(uuid.uuid4())
            entry = {"operation": operation, "at": now(), "action": action, "outcome": "requested"}
            if detail is not None:
                entry["detail"] = detail
            journal.append(entry)
            self.save(record)
            return operation

    def complete_control(self, key, operation, outcome, state=None):
        if operation is None:
            return False
        try:
            with self.lock:
                record = self.load(key)
                entry = next(item for item in record["journal"] if item.get("operation") == operation)
                entry.update(outcome=outcome, completedAt=now(), state=state)
                self.save(record)
                return True
        except (OSError, Refused, ValueError, StopIteration):
            # The engine owns the authoritative decision. A failed projection write
            # leaves the durable intent visible and must not change its outcome.
            return False

    @staticmethod
    def engine_outcome(result):
        action = result.get("action")
        accepted = action.get("accepted") if isinstance(action, dict) else result.get("accepted")
        return accepted if type(accepted) is bool else None

    def control(self, key, args, action, detail=None, safety_stop=False):
        try:
            operation = self.reserve_control(key, action, detail)
        except (OSError, Refused, ValueError):
            if not safety_stop:
                raise
            # The engine records the safe-stop decision atomically in PostgreSQL.
            # Optional gateway history must never disable that safety control.
            operation = None
        try:
            result = self.cli(key, args)
            state = result.get("state")
            accepted = self.engine_outcome(result)
        except (OSError, Refused, ValueError):
            state = accepted = None
        outcome = "accepted" if accepted is True else "refused" if accepted is False else "unconfirmed"
        recorded = self.complete_control(key, operation, outcome, state)
        with self.lock:
            self.control_generation += 1
        return {"accepted": accepted, "state": state, "journalRecorded": recorded}

    def list(self, archived=frozenset(), source_session=None):
        result = []
        with self.lock:
            for p in sorted(self.home.iterdir()):
                if p.name not in archived and p.is_dir() and not p.is_symlink() and UUID.fullmatch(p.name):
                    record = self.load(p.name)
                    if record.get("sourceSession", source_session) != source_session:
                        continue
                    result.append(subset(record, ("id", "createdAt", "run", "disposition", "previousSubmission", "revision")) |
                                  {"profile": record["intake"]["profile"], "requestSha256": record["intake"]["requestSha256"]})
        return sorted(result, key=lambda r: r["createdAt"], reverse=True)

    def cli(self, key, args, timeout=35):
        if not self.enabled:
            raise Refused("Engine is not configured.")
        home = self.location(key)
        env = dict(self.env, WORKFLOW_HOME=str(home / "workflow"), HOME=str(home))
        try:
            process = subprocess.run([self.java, "-jar", str(self.jar), *args], cwd=self.root,
                                     env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refused("Engine command interrupted; inspect the local run and resume only if appropriate.") from exc
        if process.returncode not in (0, 1, 3, 4, 5) or len(process.stdout) > MAX_OUTPUT:
            raise Refused("Engine command refused or exceeded its output limit.")
        try:
            data = json.loads(process.stdout)
        except (ValueError, UnicodeError) as exc:
            raise Refused("Engine did not return a valid state record; no success inferred.") from exc
        if not isinstance(data, dict):
            raise Refused("Invalid engine response.")
        return data

    def launch(self, key, args, action, detail=None):
        with self.lock:
            if self.busy is not None:
                raise Refused("One worker command is already running; use safe stop or wait for its gate.")
            operation = self.reserve_control(key, action, detail)
            self.busy = key
            self.busy_operation = operation
            self.control_generation += 1

        def work():
            try:
                result = self.cli(key, args, timeout=1250)
                accepted = self.engine_outcome(result)
                outcome = "accepted" if accepted is True else "refused" if accepted is False else "engine returned"
                self.complete_control(key, operation, outcome, result.get("state"))
            except (Refused, OSError, ValueError):
                self.complete_control(key, operation, "unconfirmed")
            finally:
                with self.lock:
                    self.busy = self.busy_operation = None
                    self.control_generation += 1

        try:
            threading.Thread(target=work, name="workspace-engine-driver", daemon=True).start()
        except RuntimeError:
            with self.lock:
                self.complete_control(key, operation, "not dispatched")
                self.busy = self.busy_operation = None
                self.control_generation += 1
            raise

    def submit(self, values, parent=None, *, archived=frozenset()):
        if set(values) != {"request", "criteria", "context", "clarity", "mode"}:
            raise Refused("Submit the declared intake fields exactly once.")
        analysis = classify(self.root, **values)
        with self.lock:
            if self.busy is not None:
                raise Refused("A worker command is active.")
            previous = self.load(parent) if parent else None
            if previous and previous["intake"].get("mode") == "source":
                raise Refused("Use the source brief to revise this submission.")
            if previous and previous.get("run"):
                raise Refused("An admitted engine run must use the existing scoped clarification or re-plan controls.")
            if len(self.list(archived)) >= MAX_RECORDS:
                raise Refused("Restore launch state to archive your 24 active submissions and start fresh.")
            if shutil.disk_usage(self.home).free < (2**30 if self.enabled else 2**25):
                raise Refused("Insufficient private storage. Preserve the evidence and free space before continuing.")
            key = str(uuid.uuid4())
            (self.home / key).mkdir(mode=0o700)
            record = {"id": key, "createdAt": now(), "intake": analysis, "run": None,
                      "previousSubmission": parent, "revision": (previous.get("revision",1)+1 if previous else 1),
                      "disposition": "not-admitted" if not analysis["admitted"] else
                                     "engine-unavailable" if not self.enabled else "submission-pending",
                      "journal": [{"at": now(), "action": "classify", "outcome": "recorded"}]}
            self.save(record)
            if analysis["admitted"] and self.enabled:
                try:
                    request_path = self.location(key) / "request.txt"
                    with request_path.open("x", encoding="utf-8") as request_file:
                        request_file.write(analysis["request"])
                    result = self.cli(key, ["submit", "--scenario",
                                            str(self.root / "scenarios" / analysis["profile"]),
                                            "--request-file", str(request_path)])
                    run = result.get("run")
                    if not isinstance(run, str) or not UUID.fullmatch(run) or result.get("demoMode") is not True:
                        raise Refused("Engine did not confirm a demo run.")
                    record["run"] = run
                    record["disposition"] = "submitted"
                    self.save(record)
                except Refused:
                    record["disposition"] = "submission-unconfirmed"
                    self.save(record)
                else:
                    try:
                        self.launch(key, ["run", "--run", run], "drive")
                    except (Refused, OSError, RuntimeError):
                        # The run is already mapped and can be explicitly driven from RECEIVED.
                        pass
        return self.view(key)

    def trace(self, key):
        record = self.load(key)
        if not record.get("run"):
            return None
        result = self.cli(key, ["trace", "--run", record["run"]])
        if result.get("run") != record["run"] or result.get("demoMode") is not True:
            raise Refused("Engine did not confirm the bound demo run.")
        return result

    def view(self, key, export=False):
        for _ in range(2):
            with self.lock:
                record = self.load(key)
                before = self.control_generation
            trace = None
            unavailable = False
            if record.get("run"):
                try:
                    trace = self.trace(key)
                except Refused:
                    unavailable = True
            with self.lock:
                changed = self.control_generation != before
                record = self.load(key)
                record["commandActive"] = self.busy == key
                record["journalIncomplete"] = any(entry["outcome"] == "requested"
                                                  and entry.get("operation") != self.busy_operation
                                                  for entry in record["journal"])
            if not changed:
                break
        if changed:
            # A trace from before a driver finished must not be paired with an inactive
            # command status. If the second read also overlaps, ask the browser to poll again.
            trace = None
            unavailable = True
        record.pop("sourceSession", None)
        if export:
            record["intake"] = {k: v for k, v in record["intake"].items() if k not in ("request", "criteria", "brief")}
        record["engineAvailable"] = self.enabled
        record["stateReadUnavailable"] = unavailable
        record["refreshSuggested"] = changed
        record["trace"] = public_trace(trace) if trace else None
        if record["intake"].get("mode") == "source":
            if record["trace"]:
                record["trace"]["binding"]["briefSha256"] = record["intake"]["briefSha256"]
                record["trace"]["binding"]["sourceSubmission"] = key
            if export:
                # Free-form questions, summaries, file names and task titles may echo the request.
                record["intake"] = subset(record["intake"], ("mode", "profile", "admitted", "requestSha256",
                                                           "inventorySha256", "briefSha256"))
                for task in (record["trace"] or {}).get("tasks", []):
                    if task["key"] in ("requirements", "design", "plan"):
                        task.pop("details", None)
                record["providerUsage"] = {"mode": "isolated source workflow"}
            else:
                record["providerUsage"] = {"mode": record["intake"]["source"], "cost": "No paid provider dispatch"}
        else:
            record["providerUsage"] = {"mode": "offline replay only", "requests": 0, "cost": "No model request permitted"}
        return record

    def _decide(self, key, record, values):
        """One local decision, projected onto the replay engine's typed demo gates."""
        if (set(values) != {"decision", "binding"} or values["decision"] not in ("approve", "reject")
                or record["intake"].get("mode") != "replay" or record["intake"].get("admitted") is not True):
            raise Refused("Choose approve or reject for an admitted replay.")
        decision, seen = values["decision"], values["binding"]
        flags = binding_args(seen)
        if set(seen) - {"planRevision", "baseCommit", *BINDINGS}:
            raise Refused("Unexpected candidate binding fields.")
        recorded = True
        review = str(uuid.uuid4())
        # A retry can start at the second gate. The engine still checks the
        # role order and binding under its own database lock.
        trace = self.trace(key)
        while True:
            state = trace.get("state")
            actual = trace.get("binding") or {}
            if (trace.get("run") != record["run"] or trace.get("demoMode") is not True
                    or trace.get("stopRequested") or not isinstance(actual, dict)
                    or subset(actual, seen) != seen):
                return {"accepted": False, "state": state, "journalRecorded": recorded}
            if state == "AWAITING_TECHNICAL_REVIEW":
                role, actor, expected = "technical", "codex", "AWAITING_OWNER_APPROVAL"
            elif state == "AWAITING_OWNER_APPROVAL":
                role, actor, expected = "owner", "owner", "APPROVED"
            else:
                return {"accepted": False, "state": state, "journalRecorded": recorded}
            args = ["approve", "--run", record["run"], "--role", role, "--as", actor,
                    "--decision", decision, *flags]
            result = self.control(key, args, "simulated demo " + role + " " + decision,
                                  {"binding": seen, "review": review, "simulated": True})
            recorded = recorded and result["journalRecorded"]
            result["journalRecorded"] = recorded
            if result["accepted"] is not True:
                return result
            if decision == "reject":
                expected = "REJECTED"
            if result["state"] != expected:
                return {**result, "accepted": None}
            if decision == "reject" or role == "owner":
                return result
            trace = self.trace(key)
            if trace.get("state") != "AWAITING_OWNER_APPROVAL":
                return {"accepted": False, "state": trace.get("state"), "journalRecorded": recorded}

    def action(self, key, command, values):
        record = self.load(key)
        run = record.get("run")
        if not run or not self.enabled:
            raise Refused("There is no admitted engine run.")
        args = [command, "--run", run]
        with self.lock:
            if self.load(key).get("superseded") and command != "stop":
                raise Refused("This scope was superseded. Review the new brief.")
            if record["intake"].get("mode") == "source" and command in ("decide", "replan", "clarify"):
                raise Refused("Use separate source decisions or revise the brief.")
            if self.busy is not None and command != "stop":
                raise Refused("A worker command is active.")
            if record["intake"].get("mode") == "source" and command in ("approve", "promote"):
                seen = values.get("binding")
                if (not isinstance(seen, dict) or seen.get("sourceSubmission") != key
                        or seen.get("briefSha256") != record["intake"]["briefSha256"]):
                    raise Refused("Review the current source brief and evidence before deciding.")
            if command == "clarify":
                if record["intake"]["profile"] != SAFE or set(values) != {"answer"} or values["answer"] not in ("policy-only", "policy-and-expiry"):
                    raise Refused("Choose an offered clarification; custom text cannot change a pinned replay contract.")
                self.launch(key, args + ["--answer", values["answer"], "--as", "owner"], "demo clarification",
                            {"answer": values["answer"]})
            elif command == "decide":
                return self._decide(key, record, values)
            elif command == "approve":
                if set(values) != {"role", "decision", "binding"} or values["role"] not in ("technical", "owner") or values["decision"] not in ("approve", "reject"):
                    raise Refused("Choose an explicit simulated review decision.")
                role = values["role"]
                args += ["--role", role, "--as", "codex" if role == "technical" else "owner",
                         "--decision", values["decision"], *binding_args(values["binding"])]
                return self.control(key, args, "demo " + role + " " + values["decision"],
                                    {"binding": subset(values["binding"], ("planRevision", *BINDINGS))})
            elif command == "stop" and not values:
                return self.control(key, args + ["--as", "owner", "--reason", "workspace safe stop"],
                                    "safe stop", safety_stop=True)
            elif command == "promote" and set(values) == {"binding"}:
                seen = values["binding"]
                args += binding_args(seen)
                trace = self.trace(key)
                # Reject a visibly stale view immediately. The engine repeats this
                # comparison under the row lock that starts the promotion.
                actual = trace.get("binding") or {}
                keys = ("planRevision", *BINDINGS)
                if trace.get("state") != "APPROVED" or subset(actual, keys) != subset(seen, keys):
                    return {"accepted": False, "state": trace.get("state")}
                self.launch(key, args, "demo promote", {"binding": subset(seen, keys)})
            elif command in ("resume", "replan", "run") and not values:
                if command == "run" and self.trace(key).get("state") not in ("RECEIVED", "EXECUTING"):
                    raise Refused("Use the explicit control for the current gate.")
                if command in ("resume", "replan"):
                    args += ["--as", "owner"]
                if command == "resume":
                    args += ["--reason", "workspace demo resume after safe stop"]
                elif command == "replan":
                    args += ["--reason", "workspace demo re-plan"]
                self.launch(key, args, "demo " + command)
            else:
                raise Refused("Unknown or invalid workspace action.")
        return {"accepted": True, "state": "command requested; inspect actual persisted state", "journalRecorded": True}

    def patch(self, key):
        record = self.load(key)
        trace = self.trace(key)
        if not trace or record["intake"]["profile"] not in (*PROFILES, "protected-links", "source-change", "labeled-links"):
            raise Refused("No admitted candidate.")
        release = next((t.get("output") for t in trace["tasks"] if t["key"] == "release" and t["status"] == "SUCCEEDED"), None)
        if not isinstance(release, dict) or release.get("patchSha256") != trace["binding"].get("patchSha256"):
            raise Refused("No current bound candidate patch.")
        receipt = Path(release["receiptPath"])
        run_root = self.location(key) / "workflow" / "runs" / record["run"]
        bound_file(run_root, str(receipt), release["receiptSha256"], 1_000_000)
        return bound_file(run_root, str(receipt.parent / "candidate.patch"), release["patchSha256"], 524_288).decode("utf-8", errors="strict")
