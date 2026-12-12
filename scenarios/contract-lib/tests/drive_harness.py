"""Test driver: a real harness run (real sandbox + PostgreSQL) with the builds faked and
the stdlib stub as the app, so tests can interrupt it and look for leftover processes.

python3 -I drive_harness.py <runs dir> <marker> [stub bug ...]
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent
REPO = LIB.parents[1]
sys.path[:0] = [str(LIB), str(HERE)]

import harness  # noqa: E402
from test_admission import add_file  # noqa: E402

LIB_FILES = ("admission.py", "checks.py", "client.py", "containment.py", "db.py", "harness.py",
             "importer.py", "launcher.py", "sandbox.py")
PROFILE = {"scenario": "greenfield-shortener-core", "verifier": "verify"}


def main():
    runs, marker, bugs = sys.argv[1], sys.argv[2], sys.argv[3:]
    tmp = Path(tempfile.mkdtemp(prefix="drive-harness-"))
    tmp.chmod(0o755)
    snapshot = tmp / "snapshot"
    snapshot.mkdir()
    snapshot.chmod(0o755)
    for name in LIB_FILES:
        shutil.copyfile(LIB / name, snapshot / name)
    shutil.copyfile(HERE / "stub_server.py", snapshot / "stub_server.py")
    for f in snapshot.iterdir():
        f.chmod(0o644)
    proposal = tmp / "proposal.json"
    proposal.write_text(json.dumps({"fixture": PROFILE["scenario"], "candidateDiff":
                                    add_file("shortener/pom.xml", "<project/>")
                                    + add_file("docs/shortener/README.md", "# x")}))

    def configure(verifier):
        def fake_builds(snapshot_tree, tree, bwrap, work):
            for name in ("candidate",):
                jar = verifier.jars / f"{name}.jar"
                jar.write_bytes(b"not a jar")
                jar.chmod(0o444)
            verifier.stages.update(baselineBuild="skipped", build="faked", moduleTests="faked")
            return None, "/jars/candidate.jar"
        verifier.builds = fake_builds
        verifier.app_runner = [sys.executable, "-I", "/verifier/stub_server.py", "--stage", "2",
                               "--marker", marker] + [a for b in bugs for a in ("--bug", b)]

    try:
        return harness.main(PROFILE, REPO, {}, snapshot, [str(proposal), "--runs", runs],
                            configure)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
