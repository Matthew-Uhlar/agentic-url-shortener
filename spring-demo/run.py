"""Build the verified Spring replay and start a disposable, loopback-only demo."""
import argparse
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from time import monotonic, sleep

import smoke

ROOT = Path(__file__).resolve().parents[1]
HOST = smoke.HOST
DemoError = smoke.DemoError


def clean_env():
    # A service URL, inherited Spring profile or JDBC option must never pick the database.
    return {name: os.environ[name] for name in ("PATH", "HOME", "USER", "JAVA_HOME", "LANG")
            if name in os.environ}


def postgres_bin():
    required = ("initdb", "postgres", "psql")
    if os.environ.get("PG_BINDIR"):
        candidates = [Path(os.environ["PG_BINDIR"]).resolve()]
    else:
        candidates = sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True)
        if shutil.which("initdb"):
            candidates.insert(0, Path(shutil.which("initdb")).resolve().parent)
    for folder in candidates:
        if all(os.access(folder / tool, os.X_OK) for tool in required):
            return folder
    raise DemoError("Install PostgreSQL server and client tools. Set PG_BINDIR to their bin directory.")


def available_port(port):
    if not 0 <= port <= 65535:
        raise DemoError("Port must be between 0 and 65535.")
    with socket.socket() as listener:
        try:
            listener.bind((HOST, port))
        except OSError as exc:
            raise DemoError(f"Cannot bind {HOST}:{port}. Try --port 0 for an available port.") from exc
        return listener.getsockname()[1]


def build(work, offline):
    print("Replaying the recorded tasks and checking their hashes…", flush=True)
    subprocess.run([sys.executable, "-B", ROOT / "scenarios/analytics-v2/build.py",
                    "policy-and-expiry", work / "app"], cwd=work, env=clean_env(), check=True)
    source = work / "app/shortener"
    print("Packaging the Spring service…", flush=True)
    cmd = ["mvn", "-B", "--no-transfer-progress", "-DskipTests", "package"]
    if offline:
        cmd.insert(1, "-o")
    with (work / "build.log").open("wb") as log:
        result = subprocess.run(cmd, cwd=source, env=clean_env(), stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        hint = "Retry without --offline to fill the Maven cache." if offline else "Check JDK 21 and Maven Central access."
        raise DemoError(f"Maven package failed. {hint}")
    jar = source / "target/shortener-0.1.0-SNAPSHOT.jar"
    smoke.require(jar.is_file(), "The Spring Boot JAR is missing after packaging.")
    return jar


@contextmanager
def process(work, name, command, env, stop_signal):
    with (work / (name + ".log")).open("ab") as log:
        child = subprocess.Popen(command, cwd=work, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, env=env, start_new_session=True)
        try:
            yield child
        finally:
            if child.poll() is None:
                child.send_signal(stop_signal)
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def ready(child, name, probe):
    deadline = monotonic() + 60
    while child.poll() is None:
        try:
            if probe():
                return
        except (OSError, http.client.HTTPException, DemoError):
            pass
        if monotonic() >= deadline:
            raise DemoError(f"{name} did not become healthy within 60 seconds.")
        sleep(0.25)
    raise DemoError(f"{name} exited during startup. Check the prerequisites and local ports.")


def sql(folder, port, user, password, database, statement, *, probe=False):
    result = subprocess.run([folder / "psql", "-X", "-w", "-v", "ON_ERROR_STOP=1", "-Atq",
                             "-h", HOST, "-p", str(port), "-U", user, "-d", database],
                            env={**clean_env(), "PGPASSWORD": password, "PGCONNECT_TIMEOUT": "2"},
                            text=True, input=statement, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=10)
    if result.returncode:
        if probe:
            return ""
        raise DemoError("Could not provision or check the disposable database.")
    return result.stdout.strip()


@contextmanager
def database(work, folder, app_port):
    print("Initializing disposable PostgreSQL…", flush=True)
    port = available_port(0)
    while port == app_port:
        port = available_port(0)
    admin = secrets.token_hex(24)
    password = secrets.token_hex(24)
    data = work / "db"
    pwfile = work / "bootstrap"
    pwfile.write_text(admin + "\n", encoding="ascii")
    with (work / "init.log").open("wb") as log:
        result = subprocess.run([folder / "initdb", "-D", data, "-U", "bootstrap",
                                 "-E", "UTF8", "--locale=C", "--auth=scram-sha-256",
                                 "--pwfile", pwfile], env=clean_env(), stdout=log, stderr=subprocess.STDOUT)
    pwfile.unlink()
    smoke.require(result.returncode == 0, "initdb failed. Use a non-root account with a writable temporary directory.")
    with process(work, "postgres", [folder / "postgres", "-D", data, "-h", HOST,
                                    "-p", str(port), "-k", ""], clean_env(), signal.SIGINT) as pg:
        ready(pg, "PostgreSQL", lambda: sql(folder, port, "bootstrap", admin, "postgres",
                                           "SELECT 1;", probe=True) == "1")
        # Only locally generated hexadecimal data enters this setup script.
        sql(folder, port, "bootstrap", admin, "postgres",
            f"CREATE ROLE shortener LOGIN PASSWORD '{password}';\nCREATE DATABASE shortener OWNER shortener;")
        yield port, password


@contextmanager
def serve(work, jar, folder, db, port):
    db_port, password = db
    env = {**clean_env(), "SERVER_PORT": str(port), "SERVER_ADDRESS": HOST,
           "SHORTENER_BASE_URL": f"http://{HOST}:{port}",
           "SHORTENER_DB_URL": f"jdbc:postgresql://{HOST}:{db_port}/shortener",
           "SHORTENER_DB_USER": "shortener", "SHORTENER_DB_PASSWORD": password}
    with process(work, "spring", ["java", "-jar", jar], env, signal.SIGTERM) as app:
        ready(app, "Spring Boot", lambda: smoke.health(port))
        versions = sql(folder, db_port, "shortener", password, "shortener",
                       "SELECT version FROM flyway_schema_history WHERE success ORDER BY installed_rank;")
        smoke.require(versions.splitlines() == ["1", "2", "3"], "Flyway migration verification failed.")
        print(f"Ready at http://{HOST}:{port}/actuator/health · Flyway V1–V3 verified.", flush=True)
        yield app


def run(args):
    if not sys.platform.startswith("linux") or os.geteuid() == 0:
        raise DemoError("Use a non-root Linux or WSL account, or follow the Compose instructions.")
    for command in ("git", "java", "javac", "mvn"):
        if not shutil.which(command):
            raise DemoError(f"Missing {command}. Install Git, JDK 21 and Maven 3.9.")
    folder = postgres_bin()
    port = available_port(args.port)
    with tempfile.TemporaryDirectory(prefix="spring-demo-") as path:
        work = Path(path)
        jar = build(work, args.offline)
        with database(work, folder, port) as db:
            with serve(work, jar, folder, db, port) as app:
                if not args.check:
                    print("Press Ctrl+C to stop the service and discard this database.", flush=True)
                    app.wait()
                    raise DemoError("The service stopped unexpectedly.")
                code, result = smoke.check(port)
            print("Restarting Spring against the same temporary database…", flush=True)
            with serve(work, jar, folder, db, port):
                saved = smoke.call(port, "GET", "/api/links/" + code)
                smoke.require(saved.get("url") == smoke.DESTINATION, "Link did not survive restart.")
                smoke.clicks(port, code, result["recordedClicks"])
                smoke.call(port, "HEAD", "/" + code, 302)
                print(json.dumps(dict(result, migrations=[1, 2, 3], restart="passed"), indent=2))


def interrupted(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080, help="local port (0 selects a free one)")
    parser.add_argument("--offline", action="store_true", help="use the existing Maven cache only")
    parser.add_argument("--check", action="store_true", help="check redirects, analytics and restart, then exit")
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        run(args)
    except KeyboardInterrupt:
        parser.exit(130, "Demo stopped.\n")
    except (DemoError, OSError, subprocess.SubprocessError, http.client.HTTPException) as error:
        parser.exit(1, f"Demo failed. {error}\n")
