"""Admission of an untrusted shortener proposal: read, check, apply to a private tree.

What is admissible comes from TRUSTED scenario data (scenarios/<id>/scenario.json and, for
the ambiguous scenario, the chosen answer's replay directory): the allowed paths
(`targetPaths` globs, on top of the hard prefix/escape/mode denies below), the baseline,
the requirement digests, the answer and the verifier that answer requires.

Two independent views must agree before anything is admitted:
  1. a strict parse of the git diff headers and hunks (paths, modes, operations), and
  2. a before/after manifest of the private tree once `git apply` has run.
Only additions and in-place text modifications of regular, non-executable files under
the allowed prefixes pass. Everything else is an AdmissionError (a rejection).
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

ALLOWED_PREFIXES = ("shortener/", "docs/shortener/")
# Reviewer-owned tests are copied here after admission; a candidate may never write here.
RESERVED_PREFIXES = ("shortener/src/test/java/dev/shortener/reviewer/",)
MAX_PROPOSAL_BYTES = 4 * 1024 * 1024
MAX_DIFF_BYTES = 1024 * 1024
MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 400
PATH_RE = re.compile(r"[A-Za-z0-9._@+-]+(?:/[A-Za-z0-9._@+-]+)*")
HUNK_RE = re.compile(rb"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?")
INDEX_RE = re.compile(rb"index [0-9a-f]{7,64}\.\.[0-9a-f]{7,64}(?: 100644)?")
SAFE_ENV_KEYS = ("PATH", "LC_ALL")


class AdmissionError(ValueError):
    """The proposal did not pass admission (candidate's fault: rejected)."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise AdmissionError("duplicate proposal field")
        out[key] = value
    return out


def _bad_constant(_):
    raise AdmissionError("invalid JSON number")


def read_proposal(path, fixture, requirement_sha256, answer=None, revised_sha256=None):
    """Read the proposal once (bounded, regular file) and return the patch bytes.

    With a clarification answer the proposal must name its effective revision: `answer`,
    `requirementSha256` and `revisedRequirementSha256`, all equal to the trusted values
    (a proposal for an older revision, or relabelled for another answer, is rejected)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise AdmissionError("proposal is not a regular file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                payload = stream.read(MAX_PROPOSAL_BYTES + 1)
        finally:
            os.close(fd)
    except OSError as exc:
        raise AdmissionError("could not read proposal file") from exc
    if len(payload) > MAX_PROPOSAL_BYTES:
        raise AdmissionError("proposal is too large")
    try:
        record = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique,
                            parse_constant=_bad_constant)
    except AdmissionError:
        raise
    except (ValueError, RecursionError) as exc:
        raise AdmissionError("proposal is not valid UTF-8 JSON") from exc
    if not isinstance(record, dict):
        raise AdmissionError("proposal is not a JSON object")
    if record.get("fixture") != fixture:
        raise AdmissionError("proposal fixture does not match this scenario")
    claimed = record.get("requirementSha256")
    if claimed is not None and claimed != requirement_sha256:
        raise AdmissionError("proposal names a different requirement digest")
    if "answer" in record and record["answer"] != answer:
        raise AdmissionError("proposal names a different clarification answer")
    if answer is not None:
        if record.get("answer") != answer:
            raise AdmissionError("proposal does not name the clarification answer it implements")
        if claimed is None:
            raise AdmissionError("proposal does not name its requirement digest")
        revised = record.get("revisedRequirementSha256")
        if revised is None:
            raise AdmissionError("proposal does not name its revised requirement digest")
        if revised != revised_sha256:
            raise AdmissionError("proposal names a different (stale?) revised requirement digest")
    diff = record.get("candidateDiff")
    if not isinstance(diff, str) or not diff:
        raise AdmissionError("missing candidateDiff")
    try:
        patch = diff.encode("utf-8")
    except UnicodeError as exc:
        raise AdmissionError("candidateDiff is not valid Unicode") from exc
    if len(patch) > MAX_DIFF_BYTES:
        raise AdmissionError("candidate diff exceeds 1 MiB")
    return patch


def glob_regex(pattern):
    """targetPaths glob: `**` spans directories, `*` and `?` stay within one segment."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out)


def compile_targets(patterns):
    if not isinstance(patterns, list) or not patterns or \
            not all(isinstance(p, str) and p for p in patterns):
        raise ValueError("scenario targetPaths must be a non-empty list of globs")
    return [glob_regex(p) for p in patterns]


class Scope:
    """Allowed paths: a path must match a glob of EVERY group (scenario targetPaths and,
    for a clarified scenario, the chosen answer's plan task targetPaths)."""

    def __init__(self, *groups):
        self.groups = [g for g in groups if g is not None]

    def allows(self, path):
        return all(any(t.fullmatch(path) for t in group) for group in self.groups)


def _allowed(targets, path):
    if isinstance(targets, Scope):
        return targets.allows(path)
    return any(t.fullmatch(path) for t in targets)


def check_path(path, targets=None):
    if not PATH_RE.fullmatch(path):
        raise AdmissionError("unsupported characters in a patch path")
    parts = path.split("/")
    if any(part in (".", "..") for part in parts) or ".git" in parts:
        raise AdmissionError("path escape in patch")
    if not path.startswith(ALLOWED_PREFIXES):
        raise AdmissionError("patch touches a path outside shortener/ and docs/shortener/")
    if path.startswith(RESERVED_PREFIXES) or path + "/" in RESERVED_PREFIXES:
        raise AdmissionError("patch touches the reserved reviewer-test path")
    if targets is not None and not _allowed(targets, path):
        raise AdmissionError("patch touches a path outside the scenario's targetPaths "
                             "(and the selected answer's plan task targetPaths)")
    return path


def _diff_git_path(line, targets=None):
    rest = line[len(b"diff --git a/"):]
    if not line.startswith(b"diff --git a/") or len(rest) < 4 or (len(rest) - 3) % 2:
        raise AdmissionError("malformed diff --git header")
    half = (len(rest) - 3) // 2
    a, sep, b = rest[:half], rest[half:half + 3], rest[half + 3:]
    if sep != b" b/" or a != b:
        raise AdmissionError("renames or mismatched paths are not admitted")
    try:
        return check_path(a.decode("ascii"), targets)
    except UnicodeError as exc:
        raise AdmissionError("non-ASCII patch path") from exc


def parse_diff(patch, targets=None):
    """Return {path: "add"|"modify"} from a strict reading of a git unified diff."""
    if b"\x00" in patch:
        raise AdmissionError("binary data in patch")
    if not patch.endswith(b"\n"):
        raise AdmissionError("unterminated last patch line")
    lines = patch[:-1].split(b"\n")
    if not lines[0].startswith(b"diff --git "):
        raise AdmissionError("patch must start with a diff --git header")
    files = {}
    i = 0
    while i < len(lines):
        path = _diff_git_path(lines[i], targets)
        if path in files:
            raise AdmissionError("the same path appears twice in the patch")
        i += 1
        kind = "modify"
        minus = plus = None
        while i < len(lines) and not lines[i].startswith((b"@@", b"diff --git ")):
            line = lines[i]
            if line == b"new file mode 100644":
                kind = "add"
            elif line.startswith(b"new file mode"):
                raise AdmissionError("only regular non-executable files may be added")
            elif line.startswith(b"deleted file mode"):
                raise AdmissionError("deletions are not admitted")
            elif line.startswith((b"old mode", b"new mode")):
                raise AdmissionError("mode changes are not admitted")
            elif line.startswith((b"rename ", b"copy ", b"similarity", b"dissimilarity")):
                raise AdmissionError("renames and copies are not admitted")
            elif line.startswith((b"GIT binary patch", b"Binary files")):
                raise AdmissionError("binary patches are not admitted")
            elif line.startswith(b"index "):
                if not INDEX_RE.fullmatch(line):
                    raise AdmissionError("unexpected index header (mode or format)")
            elif line.startswith(b"--- "):
                minus = line[4:]
            elif line.startswith(b"+++ "):
                plus = line[4:]
            else:
                raise AdmissionError("unexpected line in a patch header")
            i += 1
        expected_old = b"/dev/null" if kind == "add" else b"a/" + path.encode()
        if minus is None and plus is None:
            if kind != "add" or (i < len(lines) and lines[i].startswith(b"@@")):
                raise AdmissionError("a modification without content is not admitted")
        elif minus != expected_old or plus != b"b/" + path.encode():
            raise AdmissionError("---/+++ lines do not match the diff header")
        hunks = 0
        while i < len(lines) and lines[i].startswith(b"@@"):
            m = HUNK_RE.fullmatch(lines[i])
            if not m:
                raise AdmissionError("malformed hunk header")
            old = int(m.group(2) if m.group(2) is not None else 1)
            new = int(m.group(4) if m.group(4) is not None else 1)
            i += 1
            while old > 0 or new > 0:
                if i >= len(lines):
                    raise AdmissionError("truncated hunk")
                tag = lines[i][:1]
                if tag == b" ":
                    old, new = old - 1, new - 1
                elif tag == b"-":
                    old -= 1
                elif tag == b"+":
                    new -= 1
                elif tag != b"\\":
                    raise AdmissionError("hunk body does not match its header")
                if old < 0 or new < 0:
                    raise AdmissionError("hunk body does not match its header")
                i += 1
            while i < len(lines) and lines[i].startswith(b"\\ No newline"):
                i += 1
            hunks += 1
        if plus is not None and hunks == 0:
            raise AdmissionError("file section without hunks")
        files[path] = kind
        if len(files) > MAX_FILES:
            raise AdmissionError("too many files in patch")
    return files


def manifest(root):
    """{relative path: (kind, git mode, sha256)} for a tree, skipping .git.

    Canonical, git-like entries: a regular file is 100644 or 100755 (executable bit only,
    never the full permission bits, so checkout umask does not change the digest), a
    symlink is 120000 with the sha256 of its target, anything else is "other".
    """
    out = {}
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        base = Path(dirpath)
        for name in sorted(filenames) + [d for d in dirnames if (base / d).is_symlink()]:
            full = base / name
            rel = full.relative_to(root).as_posix()
            meta = os.lstat(full)
            if stat.S_ISLNK(meta.st_mode):
                out[rel] = ("link", "120000", sha256(os.readlink(full).encode()))
            elif stat.S_ISREG(meta.st_mode):
                mode = "100755" if meta.st_mode & 0o111 else "100644"
                out[rel] = ("file", mode, sha256(full.read_bytes()))
            else:
                out[rel] = ("other", "0", "")
    return out


def manifest_digest(tree_manifest):
    lines = "".join(f"{mode} {kind} {digest}\t{path}\n"
                    for path, (kind, mode, digest) in sorted(tree_manifest.items()))
    return sha256(lines.encode("utf-8"))


def _git(args, cwd, patch, env_base):
    env = {k: env_base[k] for k in SAFE_ENV_KEYS if k in env_base}
    env.update(HOME=str(cwd), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CEILING_DIRECTORIES=str(Path(cwd).parent), GIT_TERMINAL_PROMPT="0")
    env.setdefault("PATH", "/usr/bin:/bin")
    return subprocess.run(["git", "apply", *args, "-p1", "--whitespace=nowarn", "-"],
                          cwd=cwd, input=patch, capture_output=True, env=env, timeout=60)


def copy_baseline(baseline, tree):
    if baseline is None:
        Path(tree).mkdir(parents=True, exist_ok=True)
        return
    shutil.copytree(baseline, tree, symlinks=True, ignore=shutil.ignore_patterns(".git"))


def admit(patch, baseline, tree, env=None, targets=None):
    """Apply the patch to a private copy of baseline at `tree`.

    Returns {path: sha256} for every added or changed file. Raises AdmissionError.
    """
    env = env if env is not None else dict(os.environ)
    if len(patch) > MAX_DIFF_BYTES:
        raise AdmissionError("candidate diff exceeds 1 MiB")
    declared = parse_diff(patch, targets)
    copy_baseline(baseline, tree)
    before = manifest(tree)
    for path, kind in declared.items():
        if kind == "add" and path in before:
            raise AdmissionError("patch adds a file that already exists")
        if kind == "modify" and (path not in before or before[path][0] != "file"):
            raise AdmissionError("patch modifies a file that is not in the baseline")
    checked = _git(["--check"], tree, patch, env)
    if checked.returncode:
        raise AdmissionError("git apply --check refused the patch")
    applied = _git([], tree, patch, env)
    if applied.returncode:
        raise AdmissionError("git apply failed")
    after = manifest(tree)
    if set(before) - set(after):
        raise AdmissionError("patch removed files")
    changed = {p for p in after if before.get(p) != after[p]}
    if changed != set(declared):
        raise AdmissionError("applied changes differ from the declared file list")
    admitted = {}
    for path in sorted(changed):
        kind, mode, digest = after[path]
        full = Path(tree) / path
        if kind != "file" or full.is_symlink():
            raise AdmissionError("patch produced a non-regular file")
        if mode != "100644":
            raise AdmissionError("patch produced an executable file")
        data = full.read_bytes()
        if len(data) > MAX_FILE_BYTES:
            raise AdmissionError("an admitted file exceeds 256 KiB")
        if b"\x00" in data:
            raise AdmissionError("an admitted file contains binary data")
        # Every parent directory below the tree root must be a real directory.
        parent = full.parent
        while parent != Path(tree):
            if parent.is_symlink():
                raise AdmissionError("patch path goes through a symlink")
            parent = parent.parent
        admitted[path] = digest
    return admitted


def candidate_digest(admitted):
    lines = "".join(f"{p}\0{d}\n" for p, d in sorted(admitted.items()))
    return sha256(lines.encode("utf-8"))


STAGES_BY_KIND = {"greenfield": [1], "brownfield": [1, 2], "ambiguous": [1, 2, 3]}
BASELINE_STAGES_BY_KIND = {"greenfield": None, "brownfield": [1], "ambiguous": [1, 2]}


class BindingBlocked(RuntimeError):
    """Trusted scenario data is missing or malformed (operator's problem: blocked)."""


def _trusted_json(path):
    try:
        data = json.loads(Path(path).read_bytes().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise BindingBlocked(f"cannot read trusted {Path(path).name}") from exc
    if not isinstance(data, dict):
        raise BindingBlocked(f"trusted {Path(path).name} is not an object")
    return data


def plan_target_paths(plan_path):
    """Union (ordered, unique) of the task targetPaths of a trusted plan.json."""
    plan = _trusted_json(plan_path)
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise BindingBlocked("answer plan.json has no tasks")
    out = []
    for task in tasks:
        paths = task.get("targetPaths") if isinstance(task, dict) else None
        if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
            raise BindingBlocked("answer plan.json task without targetPaths")
        out += [p for p in paths if p not in out]
    return out


def bind(root, scenario_id, verifier_name, answer, baseline_arg=None):
    """Resolve everything a run is judged by from trusted scenario data.

    Raises AdmissionError when the caller's request does not fit the scenario (rejected:
    nothing is built) and BindingBlocked when the trusted data itself is unusable.
    """
    root = Path(root)
    home = root / "scenarios" / scenario_id
    scenario = _trusted_json(home / "scenario.json")
    if scenario.get("id") != scenario_id:
        raise BindingBlocked("scenario.json id does not match the verifier")
    kind = scenario.get("kind")
    if kind not in STAGES_BY_KIND:
        raise BindingBlocked("scenario.json has an unknown kind")
    try:
        targets = compile_targets(scenario.get("targetPaths"))
    except ValueError as exc:
        raise BindingBlocked(str(exc)) from exc
    requirement = home / scenario.get("requirement", "requirement.md")
    if not requirement.is_file():
        raise BindingBlocked(f"scenarios/{scenario_id}/requirement.md is missing")
    verifier_path = f"scenarios/{scenario_id}/contract/{verifier_name}"
    binding = {
        "kind": kind, "targets": targets, "targetPaths": scenario["targetPaths"],
        "requirementSha256": sha256(requirement.read_bytes()), "answer": None,
        "revisedRequirementSha256": None, "verifierPath": verifier_path,
        "stages": STAGES_BY_KIND[kind], "baselineStages": BASELINE_STAGES_BY_KIND[kind],
    }
    clarification = scenario.get("clarification")
    if clarification is None:
        if answer is not None:
            raise AdmissionError("this scenario has no clarification; --answer is not accepted")
        if scenario.get("verifier") != verifier_path:
            raise BindingBlocked("scenario.json names a different verifier")
    else:
        if answer is None:
            raise AdmissionError("ambiguous scenario: --answer is required")
        options = clarification.get("options") or {}
        replay = scenario.get("replayByAnswer") or {}
        if answer not in options or answer not in replay:
            raise AdmissionError("unknown clarification answer")
        answer_dir = (home / replay[answer]).resolve()
        if home.resolve() not in answer_dir.parents:
            raise BindingBlocked("replayByAnswer points outside the scenario")
        named = _trusted_json(answer_dir / "verifier.json").get("verifier")
        if named != verifier_path:
            raise AdmissionError(f"answer '{answer}' requires {named}, not {verifier_path}")
        revised = answer_dir / "requirements.json"
        revised_data = _trusted_json(revised)
        if revised_data.get("answer") != answer:
            raise BindingBlocked("answer requirements.json names a different answer")
        answer_paths = plan_target_paths(answer_dir / "plan.json")
        try:
            answer_targets = compile_targets(answer_paths)
        except ValueError as exc:
            raise BindingBlocked("answer plan.json: " + str(exc)) from exc
        binding.update(answer=answer, revisedRequirementSha256=sha256(revised.read_bytes()),
                       answerQuestion=clarification.get("id"), answerTargetPaths=answer_paths,
                       targets=Scope(targets, answer_targets))
    baseline = home / scenario.get("baseline", "baseline")
    if not baseline.is_dir():
        raise BindingBlocked("trusted baseline directory is missing")
    if baseline_arg is not None and Path(baseline_arg).resolve() != baseline.resolve():
        raise AdmissionError("--baseline differs from the scenario's trusted baseline")
    binding["baseline"] = baseline
    return binding
