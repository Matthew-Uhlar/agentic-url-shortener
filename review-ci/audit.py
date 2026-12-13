"""Read only an extracted public snapshot, built artifacts and an isolated virtual environment."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from zipfile import ZipFile

TOOLS = {
    "grype": ("anchore/grype", "0.122.1", "amd64",
              "f1ba7e2917ee1395618de20a98da0aa7c0fb1788927797651047c50502a37538"),
    "gitleaks": ("gitleaks/gitleaks", "8.30.1", "x64",
                 "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"),
}
RULES = "S102,S307,S506,S602,S605,S609,S610,S611,S701,S702"


def install(name, temp):
    repo, version, arch, digest = TOOLS[name]
    url = f"https://github.com/{repo}/releases/download/v{version}/{name}_{version}_linux_{arch}.tar.gz"
    path = temp / (name + ".tgz")
    with urllib.request.urlopen(url, timeout=90) as response, path.open("xb") as fp:
        shutil.copyfileobj(response, fp)
    with path.open("rb") as fp:
        if hashlib.file_digest(fp, "sha256").hexdigest() != digest:
            raise ValueError("Untrusted scanner download")
    exe = temp / name
    with tarfile.open(path) as tf, exe.open("xb") as fp:
        info = tf.getmember(name)
        if not info.isfile():
            raise ValueError("Expected a regular executable")
        shutil.copyfileobj(tf.extractfile(info), fp)
    exe.chmod(0o500)
    return exe


def assess(report):
    totals = Counter()
    block = 0
    for item in report["matches"]:
        issue = item["vulnerability"]
        severity = issue["severity"]
        if severity not in ("Critical", "High", "Medium", "Low", "Negligible", "Unknown"):
            raise ValueError("Unrecognized severity")
        totals[severity] += 1
        if severity == "Critical" or (severity == "High" and issue["fix"]["state"] == "fixed"):
            block += 1
    return {"matchesBySeverity": dict(sorted(totals.items())), "blocking": block}


def reviewed(root, finding, known):
    if finding["RuleID"] != "generic-api-key":
        return False
    path = Path(finding["File"]).resolve()
    key = path.relative_to(root).as_posix()
    if key not in known:
        return False
    expected, *lines = known[key]
    return (finding["StartLine"] == finding["EndLine"] and finding["StartLine"] in lines
            and hashlib.sha256(path.read_bytes()).hexdigest() == expected)


def inspect(root, envdir, results, image=None):
    """Download verified scanner tools. No raw source matches or scanner output leave this process."""
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        env = {"HOME": folder, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
               "GRYPE_CHECK_FOR_APP_UPDATE": "false", "GRYPE_DB_CACHE_DIR": str(tmp / "db"),
               "GRYPE_DB_VALIDATE_AGE": "true", "GRYPE_DB_MAX_ALLOWED_BUILT_AGE": "72h",
               "GRYPE_DB_VALIDATE_BY_HASH_ON_START": "true", "GRYPE_EXTERNAL_SOURCES_ENABLE": "false"}

        def run(args, timeout=300):
            return subprocess.run(args, cwd=tmp, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)

        leak = install("gitleaks", tmp)
        checked = run([leak, "dir", "--no-banner", "--redact=100", "--ignore-gitleaks-allow",
                       "--exit-code=23", "--report-format=json", "--report-path=-", str(root)])
        if checked.returncode not in (0, 23):
            raise RuntimeError("Secret scanner did not complete")
        known = json.loads(Path(__file__).with_name("reviewed-matches.json").read_bytes())
        findings = json.loads(checked.stdout)
        if not isinstance(findings, list) or bool(findings) != bool(checked.returncode):
            raise RuntimeError("Inconsistent secret scan status")
        unexpected = sum(not reviewed(root, item, known) for item in findings)
        results["gitleaks"] = {"version": TOOLS["gitleaks"][1], "priorReviewed": len(findings) - unexpected,
                                 "unreviewed": unexpected}
        ruff = envdir / "bin/ruff"
        source = run([ruff, "check", "--isolated", "--no-cache", "--select", RULES, "--output-format=json", str(root)])
        if source.returncode not in (0, 1):
            raise RuntimeError("Python security lint did not complete")
        results["ruff"] = {"version": "0.15.0", "rules": RULES, "issues": len(json.loads(source.stdout))}
        print("Completed redacted source checks.", flush=True)

        grype = install("grype", tmp)
        if run([grype, "db", "update", "-q"]).returncode:
            raise RuntimeError("Cannot refresh advisory data")
        env["GRYPE_DB_AUTO_UPDATE"] = "false"
        results["grype"] = {"version": TOOLS["grype"][1]}
        jar = root / "workflow/target/workflow-0.1.0-SNAPSHOT.jar"
        with ZipFile(jar) as bundle:
            count = sum(n.startswith("BOOT-INF/lib/") and n.endswith(".jar") for n in bundle.namelist())
        packages, = envdir.glob("lib/python*/site-packages")
        distributions = len(list(packages.glob("*.dist-info")))
        if count < 1 or distributions < 6:
            raise ValueError("Expected the repackaged workflow and a populated virtual environment")
        results["workflowLibraries"] = count
        results["pythonDistributions"] = distributions
        inventory = tmp / "application"
        inventory.mkdir()
        shutil.copyfile(jar, inventory / "workflow.jar")
        targets = {"workflow": "dir:" + str(inventory), "python": "dir:" + str(packages)}
        if image:
            targets["image"] = "docker-archive:" + str(image)
        for name, target in targets.items():
            report = run([grype, target, "-q", "-o", "json"])
            if report.returncode:
                raise RuntimeError(f"Dependency scanner failed for {name}")
            doc = json.loads(report.stdout)
            results["grype"][name] = assess(doc)
            stamp = str(doc.get("descriptor", {}).get("db", {}).get("built", ""))
            if re.fullmatch("[0-9T:Z.+-]{10,48}", stamp):
                results["grype"]["databaseBuilt"] = stamp
            print(name, results["grype"][name], flush=True)
        if (unexpected or source.returncode or
                any(results["grype"][name]["blocking"] for name in targets)):
            raise RuntimeError("Review required. Inspect findings locally before release.")
