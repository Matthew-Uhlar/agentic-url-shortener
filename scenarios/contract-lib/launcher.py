"""Trusted controller inside one bubblewrap sandbox (runs as root there; see sandbox.py).

Usage: python3 -I launcher.py <spec.json>

Candidate code (Maven and its plugins, the module tests, the app) only ever runs as the
'nobody' account with RLIMIT_NPROC / RLIMIT_FSIZE / RLIMIT_CORE set, its output piped
through a size-capped log writer, and every 'nobody' process is killed (kill(-1) from a
helper that has become 'nobody') once a step is over. PostgreSQL runs as 'postgres'.

mode "build": copy /src to /w/tree, `mvn package -DskipTests` offline against the
  read-only /m2repo with a generated settings.xml, kill leftovers, import the jar into
  /io/out with no links followed at any component (importer.py). With "test": start a
  throwaway PostgreSQL, run `mvn test` against it as a scoped role, export the surefire
  XML reports the same way.
mode "app": start PostgreSQL (scoped app role, checker role, statement log) and serve
  JSON commands on stdin: {"cmd":"start","jar":...}, {"cmd":"stop"}, {"cmd":"stop-db"}.
  HTTP is forwarded from the Unix socket /io/http.sock to the current app port.
Events go to stdout as one JSON object per line.
"""
import collections
import json
import os
import pwd
import resource
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import importer  # noqa: E402

JAR = "shortener/target/shortener-0.1.0-SNAPSHOT.jar"
REPORTS = "shortener/target/surefire-reports"
JAR_CAP = 128 << 20
REPORT_CAP = 8 << 20
REPORTS_TOTAL = 64 << 20
MAX_REPORTS = 1000
NPROC = 1024
FSIZE = 256 << 20
LOG_HEAD, LOG_TAIL = 16 << 10, 96 << 10
APP_ROLE, CHECKER_ROLE, ADMIN_ROLE, DB = "shortener_app", "verify_checker", "verify_admin", "shortener"
SETTINGS = ("<settings><localRepository>/m2repo</localRepository><offline>true</offline>"
            "<interactiveMode>false</interactiveMode></settings>\n")

_out_lock = threading.Lock()


def event(**fields):
    with _out_lock:
        sys.stdout.write(json.dumps(fields) + "\n")
        sys.stdout.flush()


def ids(name):
    entry = pwd.getpwnam(name)
    return entry.pw_uid, entry.pw_gid


PG_FSIZE = 512 << 20  # bounds the host-visible statement log (PostgreSQL ignores SIGXFSZ)


def as_user(account, limits=False, fsize=None):
    def drop():
        if fsize:
            resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        if limits:
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            resource.setrlimit(resource.RLIMIT_FSIZE, (FSIZE, FSIZE))
            resource.setrlimit(resource.RLIMIT_NPROC, (NPROC, NPROC))
        os.setgroups([])
        os.setgid(account[1])
        os.setuid(account[0])
    return drop


def own(path, account, mode=0o700):
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, account[0], account[1])
    path.chmod(mode)


def chown_tree(root, account):
    for dirpath, dirnames, filenames in os.walk(root):
        os.chown(dirpath, *account)
        for name in filenames + dirnames:
            os.chown(os.path.join(dirpath, name), *account, follow_symlinks=False)


def kill_user(account, rounds=3):
    """SIGKILL every process of this account in the (pid-namespaced) sandbox: a helper
    exec'd as that account calls kill(-1), which spares only itself and pid 1."""
    for _ in range(rounds):
        subprocess.run([sys.executable, "-I", "-c",
                        "import os, signal\ntry:\n    os.kill(-1, signal.SIGKILL)\n"
                        "except OSError:\n    pass\n"],
                       user=account[0], group=account[1], extra_groups=[],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        time.sleep(0.1)


class CappedLog:
    """Keeps the first LOG_HEAD and last LOG_TAIL bytes of a stream; drops the middle."""

    def __init__(self, path):
        self.path, self.head, self.tail, self.size, self.dropped = path, bytearray(), \
            collections.deque(), 0, 0

    def pump(self, stream):
        try:
            for chunk in iter(lambda: stream.read1(65536), b""):
                room = LOG_HEAD - len(self.head)
                if room > 0:
                    self.head += chunk[:room]
                    chunk = chunk[room:]
                if chunk:
                    self.tail.append(chunk)
                    self.size += len(chunk)
                    while self.size - len(self.tail[0]) >= LOG_TAIL:
                        self.size -= len(self.tail[0])
                        self.dropped += len(self.tail.popleft())
        except (OSError, ValueError):
            pass
        finally:
            self.write()

    def write(self):
        mid = f"\n...[{self.dropped} bytes omitted]...\n".encode() if self.dropped else b""
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(bytes(self.head) + mid + b"".join(self.tail))
        os.replace(tmp, self.path)


def spawn_logged(argv, env, cwd, log_path, account):
    proc = subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            preexec_fn=as_user(account, limits=True), start_new_session=True)
    log = CappedLog(log_path)
    thread = threading.Thread(target=log.pump, args=(proc.stdout,), daemon=True)
    thread.start()
    return proc, thread


def run_logged(argv, env, cwd, log_path, account, seconds):
    proc, thread = spawn_logged(argv, env, cwd, log_path, account)
    try:
        code = proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        code = "timeout"
    kill_user(account)
    proc.wait()
    thread.join(10)
    return code


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Postgres:
    def __init__(self, pg_bin, base, socket_dir, log_path, statements):
        self.bin, self.base, self.socket_dir = Path(pg_bin), Path(base), Path(socket_dir)
        self.log_path, self.statements = Path(log_path), statements
        self.proc, self.port, self.password = None, None, secrets.token_hex(24)
        self.account = ids("postgres")

    def psql(self, database, sql):
        return subprocess.run([str(self.bin / "psql"), "-X", "-q", "-v", "ON_ERROR_STOP=1",
                               "-h", str(self.socket_dir), "-p", str(self.port),
                               "-U", ADMIN_ROLE, "-d", database, "-c", sql],
                              capture_output=True, timeout=60, stdin=subprocess.DEVNULL)

    def start(self):
        own(self.base, self.account)
        own(self.socket_dir, self.account)
        data = self.base / "data"
        init = subprocess.run([str(self.bin / "initdb"), "-D", str(data), "-U", ADMIN_ROLE,
                               "--auth=reject", "-E", "UTF8", "--no-locale"],
                              capture_output=True, preexec_fn=as_user(self.account),
                              cwd=self.base, stdin=subprocess.DEVNULL)
        if init.returncode:
            return "initdb"
        # Unix socket (dir 0700 'postgres': unreachable for 'nobody'): admin and checker.
        # TCP: only the scoped app role, only its database, password-authenticated.
        (data / "pg_hba.conf").write_text(
            f"local all {ADMIN_ROLE} trust\nlocal {DB} {CHECKER_ROLE} trust\n"
            f"host {DB} {APP_ROLE} 127.0.0.1/32 scram-sha-256\n")
        self.port = free_port()
        options = ["-c", "listen_addresses=127.0.0.1", "-c", f"port={self.port}",
                   "-c", f"unix_socket_directories={self.socket_dir}", "-c", "fsync=off",
                   "-c", "full_page_writes=off", "-c", "synchronous_commit=off",
                   "-c", "password_encryption=scram-sha-256", "-c", "max_connections=60"]
        if self.statements:
            # %c (session id) and %a (application_name) attribute every line to a session.
            options += ["-c", "log_statement=all",
                        "-c", "log_line_prefix=%m [%p] user=%u sess=%c app=%a "]
        log = open(self.log_path, "ab")
        self.proc = subprocess.Popen([str(self.bin / "postgres"), "-D", str(data), *options],
                                     stdout=log, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, cwd=self.base,
                                     preexec_fn=as_user(self.account, fsize=PG_FSIZE))
        log.close()
        end = time.monotonic() + 30
        while time.monotonic() < end:
            ready = subprocess.run([str(self.bin / "pg_isready"), "-q", "-h", str(self.socket_dir),
                                    "-p", str(self.port)], capture_output=True)
            if ready.returncode == 0:
                break
            time.sleep(0.2)
        else:
            return "start"
        made = self.psql("postgres",
                         f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD '{self.password}' NOSUPERUSER "
                         f"NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS; "
                         f"CREATE ROLE {CHECKER_ROLE} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                         f"NOREPLICATION NOBYPASSRLS NOINHERIT;")
        if made.returncode:
            return "roles"
        made = self.psql("postgres", f"CREATE DATABASE {DB} OWNER {APP_ROLE}")
        if made.returncode:
            return "createdb"
        return None

    def app_env(self):
        return {"SHORTENER_DB_URL": f"jdbc:postgresql://127.0.0.1:{self.port}/{DB}",
                "SHORTENER_DB_USER": APP_ROLE, "SHORTENER_DB_PASSWORD": self.password}

    def stop(self):
        if self.proc is None or self.proc.poll() is not None:
            return
        self.proc.send_signal(signal.SIGINT)  # fast shutdown: ends open sessions
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


# ---------------------------------------------------------------- build (+ module tests)

# Resolver named locks in-process (rwlock-local + static name mapper): nothing is created
# under the read-only /m2repo, so a warmed cache works as 'nobody' (Maven 3.9 / Resolver 1.9).
RESOLVER_LOCKS = ("-Daether.syncContext.named.factory=rwlock-local",
                  "-Daether.syncContext.named.nameMapper=static")
# JUnit extension autodetection off (a system property beats junit-platform.properties).
TEST_FLAGS = ("-Djunit.jupiter.extensions.autodetection.enabled=false",)


def maven_argv(spec, settings):
    return [spec["mvn"], *RESOLVER_LOCKS, "-o", "-B", "-q", "-s", str(settings),
            "-gs", str(settings), f"-Dmaven.repo.local={spec['repo']}", "-f",
            "shortener/pom.xml"]


def build_mode(spec):
    nobody = ids("nobody")
    out = Path("/io/out")
    tree = Path("/w/tree")
    shutil.copytree(spec["src"], tree, symlinks=True)
    chown_tree(tree, nobody)
    home = Path("/w/home")
    own(home, nobody)
    settings = Path("/w/m2/settings.xml")
    settings.parent.mkdir(mode=0o755)
    settings.write_text(SETTINGS)
    settings.chmod(0o644)
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": spec.get("lcAll", "C"), "HOME": str(home),
           "JAVA_HOME": spec["javaHome"], "MAVEN_SKIP_RC": "1",
           "MAVEN_OPTS": "-Xmx1g -XX:+UseSerialGC -XX:TieredStopAtLevel=1",
           "JAVA_TOOL_OPTIONS": "-Xmx768m"}
    mvn = maven_argv(spec, settings)
    code = run_logged([*mvn, "-DskipTests", "package"], env, tree, out / "build.log", nobody,
                      spec["seconds"])
    result = {"event": "built", "exit": code, "jar": False}
    if code == 0:
        try:
            result["jarSha256"], result["jarSize"] = importer.import_file(
                str(tree), JAR, str(out / "app.jar"), JAR_CAP)
            result["jar"] = True
        except importer.ImportRefused as refused:
            result["refused"] = str(refused)[:200]
    event(**result)
    if not (spec.get("test") and result["jar"]):
        return 0
    pg = Postgres(spec["pgBin"], "/w/pg", "/w/pgsock", "/w/pg.log", statements=False)
    failed = pg.start()
    if failed:
        event(event="postgres-failed", step=failed)
        return 3
    # A clean report destination, created by nobody's test run only: whatever the build
    # left (or a candidate shipped) under target/surefire-reports is gone first.
    stale = tree / REPORTS
    if stale.is_symlink() or stale.is_file():
        stale.unlink()
    elif stale.exists():
        shutil.rmtree(stale)
    try:
        code = run_logged([*mvn, *TEST_FLAGS, "test"], {**env, **pg.app_env()}, tree,
                          out / "test.log", nobody, spec["seconds"])
    finally:
        pg.stop()
    reports = out / "reports"
    reports.mkdir(mode=0o700)
    names, total = importer.list_regular(str(tree), REPORTS, ".xml", MAX_REPORTS), 0
    exported = 0
    for name in names:
        try:
            _, size = importer.import_file(str(tree), f"{REPORTS}/{name}", str(reports / name),
                                           REPORT_CAP)
        except importer.ImportRefused:
            continue
        exported += 1
        total += size
        if total > REPORTS_TOTAL:
            break
    event(event="tested", exit=code, reports=exported)
    return 0


# ---------------------------------------------------------------- app

def pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s, how in ((dst, socket.SHUT_WR), (src, socket.SHUT_RD)):
            try:
                s.shutdown(how)
            except OSError:
                pass


def forward(server, target):
    while True:
        try:
            conn, _ = server.accept()
        except OSError:
            return
        port = target.get("port")
        try:
            if port is None:
                raise OSError("no app")
            upstream = socket.create_connection(("127.0.0.1", port), timeout=5)
            upstream.settimeout(None)
        except OSError:
            conn.close()
            continue
        for a, b in ((conn, upstream), (upstream, conn)):
            threading.Thread(target=pipe, args=(a, b), daemon=True).start()


class App:
    def __init__(self, spec, pg, nobody):
        self.spec, self.pg, self.nobody = spec, pg, nobody
        self.proc, self.thread, self.generation = None, None, 0

    def start(self, jar, target):
        self.generation += 1
        gen = self.generation
        app_dir = Path(f"/w/app{gen}")
        own(app_dir, self.nobody)
        port = free_port()
        env = dict(self.spec["env"])
        env.update(HOME=str(app_dir), SERVER_PORT=str(port), **self.pg.app_env())
        argv = [a.replace("{jar}", jar).replace("{tmp}", str(app_dir)) for a in self.spec["app"]]
        self.proc, self.thread = spawn_logged(argv, env, app_dir, Path(f"/io/app{gen}.log"),
                                              self.nobody)
        target["port"] = port
        proc = self.proc
        event(event="app-started", generation=gen)

        def watch():
            event(event="app-exited", generation=gen, code=proc.wait())
        threading.Thread(target=watch, daemon=True).start()

    def stop(self, target):
        target["port"] = None
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.send_signal(signal.SIGTERM)
                try:
                    self.proc.wait(15)
                except subprocess.TimeoutExpired:
                    pass
            kill_user(self.nobody)
            self.proc.wait()
            self.thread.join(10)
            self.proc = None
        event(event="app-stopped", generation=self.generation)


def app_mode(spec):
    nobody = ids("nobody")
    pg = Postgres(spec["pgBin"], "/w/pg", "/io/pg", "/io/pg/server.log", statements=True)
    failed = pg.start()
    if failed:
        event(event="postgres-failed", step=failed)
        return 3
    event(event="postgres-ready", port=pg.port, appRole=APP_ROLE, checkerRole=CHECKER_ROLE,
          adminRole=ADMIN_ROLE, database=DB)
    target = {"port": None}
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind("/io/http.sock")
    server.listen(64)
    threading.Thread(target=forward, args=(server, target), daemon=True).start()
    app = App(spec, pg, nobody)
    try:
        for line in sys.stdin:
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            if cmd.get("cmd") == "start":
                app.stop(target) if app.proc else None
                app.start(cmd["jar"], target)
            elif cmd.get("cmd") == "stop":
                app.stop(target)
            elif cmd.get("cmd") == "stop-db":
                pg.stop()
                event(event="db-stopped")
        return 0
    finally:
        target["port"] = None
        kill_user(nobody)
        pg.stop()


def main():
    spec = json.loads(Path(sys.argv[1]).read_text())
    os.umask(0o022)
    if spec["mode"] == "build":
        return build_mode(spec)
    return app_mode(spec)


if __name__ == "__main__":
    sys.exit(main())
