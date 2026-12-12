"""Aggregate resource containment for every sandbox of one verifier run (a cgroup).

Every bwrap sandbox of a run (builds, module tests, the app phase) is started inside ONE
child cgroup created under the verifier's own cgroup, with:
  - memory: MEMORY_MAX bytes for everything together (no swap beyond it), OOM-killed above,
  - pids:   PIDS_MAX tasks (threads included),
  - cpu:    CPUS CPUs of bandwidth (quota/period).
The verifier itself stays outside, so it survives an OOM kill and records the verdict.

cgroup v2 is preferred (memory.max, pids.max, cpu.max in a child of our own v2 cgroup;
the three controllers must be available and enabled for children of that cgroup). On a
hybrid/legacy host whose controllers are bound to cgroup v1 hierarchies, the same limits
are set through v1 (memory.limit_in_bytes + memory.memsw.limit_in_bytes, pids.max,
cpu.cfs_quota_us). Every limit is written AND read back; if any controller is missing or
a limit does not stick, create() raises Unavailable and the run is `blocked`.

Environment overrides (operator only): VERIFY_MEMORY_MAX (bytes), VERIFY_PIDS_MAX,
VERIFY_CPUS.
"""
import os
import signal
import time
import uuid
from pathlib import Path

MEMORY_MAX = 6 << 30
PIDS_MAX = 4096
CPUS = 3
PERIOD = 100000
CONTROLLERS = ("memory", "pids", "cpu")


class Unavailable(RuntimeError):
    """No enforceable cgroup could be created here (the run is blocked)."""


def limits_from_env(environ=None):
    environ = os.environ if environ is None else environ
    cpus = int(environ.get("VERIFY_CPUS", min(CPUS, os.cpu_count() or 1)))
    return {"memoryMax": int(environ.get("VERIFY_MEMORY_MAX", MEMORY_MAX)),
            "pidsMax": int(environ.get("VERIFY_PIDS_MAX", PIDS_MAX)),
            "cpus": max(1, cpus)}


def _read(path):
    return Path(path).read_text().strip()


def _write(path, value):
    with open(path, "w") as stream:
        stream.write(str(value))


def _own_cgroups(proc="/proc/self/cgroup"):
    """{"": v2 path, "memory": v1 path, ...} from /proc/self/cgroup."""
    out = {}
    for line in Path(proc).read_text().splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        _, names, path = parts
        if names == "":
            out[""] = path
        for name in names.split(","):
            if name:
                out[name] = path
    return out


def _mounts(mountinfo="/proc/self/mountinfo"):
    """[(mount point, fstype, super options)] of cgroup filesystems."""
    out = []
    for line in Path(mountinfo).read_text().splitlines():
        left, _, right = line.partition(" - ")
        fields, tail = left.split(), right.split()
        if len(fields) >= 5 and len(tail) >= 3 and tail[0] in ("cgroup", "cgroup2"):
            out.append((fields[4].replace("\\040", " "), tail[0], tail[2].split(",")))
    return out


class Group:
    """One run's cgroup (v2: one directory; v1: one directory per controller)."""

    def __init__(self, kind, dirs, limits):
        self.kind, self.dirs, self.limits = kind, dirs, limits  # dirs: {controller: Path}
        self.closed = False

    def describe(self):
        return {"kind": self.kind, "memoryMax": self.limits["memoryMax"],
                "pidsMax": self.limits["pidsMax"], "cpus": self.limits["cpus"],
                "paths": sorted({str(p) for p in self.dirs.values()})}

    def _procs_files(self):
        seen, out = set(), []
        for path in self.dirs.values():
            if path not in seen:
                seen.add(path)
                out.append(path / "cgroup.procs")
        return out

    def enter(self):
        """preexec_fn: move the calling (child) process into the group, every controller."""
        for procs in self._procs_files():
            _write(procs, 0)

    def pids(self):
        found = set()
        for procs in self._procs_files():
            try:
                found.update(int(p) for p in _read(procs).split())
            except (OSError, ValueError):
                pass
        return found

    def kill_all(self, seconds=10):
        """SIGKILL everything in the group (cgroup.kill on v2), until it is empty."""
        kill_file = self.dirs["memory"] / "cgroup.kill"
        end = time.monotonic() + seconds
        while True:
            pids = self.pids()
            if not pids:
                return True
            if self.kind == "cgroup2" and kill_file.exists():
                try:
                    _write(kill_file, 1)
                except OSError:
                    pass
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            if time.monotonic() > end:
                return False
            time.sleep(0.05)

    def stats(self):
        mem = self.dirs["memory"]
        out = {}
        try:
            if self.kind == "cgroup2":
                events = dict(line.split() for line in _read(mem / "memory.events").splitlines())
                out["oomKills"] = int(events.get("oom_kill", 0))
                peak = mem / "memory.peak"
                if peak.exists():
                    out["memoryPeak"] = int(_read(peak))
            else:
                out["oomKills"] = _v1_oom_kills(mem)
                out["memoryFailcnt"] = int(_read(mem / "memory.failcnt"))
                out["memoryPeak"] = int(_read(mem / "memory.max_usage_in_bytes"))
            pids_peak = self.dirs["pids"] / "pids.peak"
            if pids_peak.exists():
                out["pidsPeak"] = int(_read(pids_peak))
        except (OSError, ValueError):
            pass
        return out

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.kill_all()
        for path in sorted(set(self.dirs.values()), key=lambda p: -len(p.parts)):
            for _ in range(50):
                try:
                    path.rmdir()
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    time.sleep(0.1)


def _v1_oom_kills(mem):
    try:
        for line in _read(mem / "memory.oom_control").splitlines():
            key, _, value = line.partition(" ")
            if key == "oom_kill":
                return int(value)
    except (OSError, ValueError):
        pass
    return 0


def _v2(limits, name, root=None, proc="/proc/self/cgroup", mountinfo="/proc/self/mountinfo"):
    own = _own_cgroups(proc).get("")
    mounts = [m for m in _mounts(mountinfo) if m[1] == "cgroup2"]
    if own is None or not mounts:
        raise Unavailable("no cgroup v2 hierarchy")
    base = Path(root or mounts[0][0])
    parent = base / own.lstrip("/")
    unit = os.environ.get("VERIFY_DELEGATED_UNIT")
    if unit:
        if parent.name != "supervisor" or parent.parent.name != unit:
            raise Unavailable("verifier is outside its dedicated systemd subgroup")
        parent = parent.parent
    available = _read(parent / "cgroup.controllers").split()
    missing = [c for c in CONTROLLERS if c not in available]
    if missing:
        raise Unavailable("cgroup v2 controllers not available here: " + ",".join(missing))
    enabled = _read(parent / "cgroup.subtree_control").split()
    want = [c for c in CONTROLLERS if c not in enabled]
    if want:
        try:
            _write(parent / "cgroup.subtree_control", " ".join("+" + c for c in want))
        except OSError as error:
            raise Unavailable(f"cannot enable cgroup v2 controllers ({error.strerror})")
    child = parent / name
    try:
        child.mkdir()
    except OSError as error:
        raise Unavailable(f"cannot create a cgroup v2 child ({error.strerror})")
    group = Group("cgroup2", {c: child for c in CONTROLLERS}, limits)
    try:
        values = {"memory.max": limits["memoryMax"], "memory.swap.max": 0,
                  "pids.max": limits["pidsMax"],
                  "cpu.max": f"{limits['cpus'] * PERIOD} {PERIOD}"}
        for key, value in values.items():
            if key == "memory.swap.max" and not (child / key).exists():
                continue
            _write(child / key, value)
            if _read(child / key) != str(value):
                raise Unavailable(f"{key} did not take effect")
    except OSError as error:
        group.close()
        raise Unavailable(f"cannot set cgroup v2 limits ({error.strerror})")
    except Unavailable:
        group.close()
        raise
    return group


def _v1(limits, name, proc="/proc/self/cgroup", mountinfo="/proc/self/mountinfo"):
    own = _own_cgroups(proc)
    mounts = {}
    for point, kind, options in _mounts(mountinfo):
        if kind == "cgroup":
            for c in CONTROLLERS:
                if c in options:
                    mounts.setdefault(c, point)
    missing = [c for c in CONTROLLERS if c not in mounts or c not in own]
    if missing:
        raise Unavailable("cgroup v1 controllers not mounted: " + ",".join(missing))
    dirs = {}
    group = Group("cgroup1", dirs, limits)
    try:
        for c in CONTROLLERS:
            path = Path(mounts[c]) / own[c].lstrip("/") / name
            if path not in dirs.values():
                path.mkdir()
            dirs[c] = path
        memory, cpu = dirs["memory"], dirs["cpu"]
        settings = [(memory / "memory.limit_in_bytes", limits["memoryMax"]),
                    (dirs["pids"] / "pids.max", limits["pidsMax"]),
                    (cpu / "cpu.cfs_period_us", PERIOD),
                    (cpu / "cpu.cfs_quota_us", limits["cpus"] * PERIOD)]
        if (memory / "memory.memsw.limit_in_bytes").exists():
            settings.insert(1, (memory / "memory.memsw.limit_in_bytes", limits["memoryMax"]))
        for path, value in settings:
            _write(path, value)
            if _read(path) != str(value):
                raise Unavailable(f"{path.name} did not take effect")
    except OSError as error:
        group.close()
        raise Unavailable(f"cannot create a cgroup v1 group ({error.strerror})")
    except Unavailable:
        group.close()
        raise
    return group


def create(limits=None, name=None, proc="/proc/self/cgroup", mountinfo="/proc/self/mountinfo"):
    """A new, enforced cgroup for one run, or Unavailable (with every reason tried)."""
    limits = limits or limits_from_env()
    name = name or "verify-" + uuid.uuid4().hex[:12]
    reasons = []
    for attempt in (_v2, _v1):
        try:
            return attempt(limits, name, proc=proc, mountinfo=mountinfo)
        except Unavailable as error:
            reasons.append(str(error))
        except OSError as error:
            reasons.append(f"{attempt.__name__}: {error}")
    raise Unavailable("; ".join(reasons))
