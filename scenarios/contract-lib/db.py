"""Trusted storage access for the checks, from the host, over the sandbox's PostgreSQL socket.

Two roles, neither of which the app can use (the socket directory is 0700 'postgres'
inside the sandbox and pg_hba admits only the scoped app role over TCP):
  - verify_checker: NOSUPERUSER; SELECT on the app's tables and INSERT on click_event,
    granted just before use (never the app role, never a superuser);
  - verify_admin: the bootstrap superuser, used only for grants and to inject storage
    failures (a NOT VALID CHECK (false) constraint, a held lock).
Every session pins search_path to pg_catalog so candidate-defined objects in `public`
cannot shadow anything, and table names are always schema-qualified.
"""
import json
import os
import select
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

CHECKER, ADMIN, DATABASE = "verify_checker", "verify_admin", "shortener"
MAX_OUTPUT = 1 << 20
PRELUDE = ("SET search_path = pg_catalog;\nSET statement_timeout = '15s';\n"
           "SET client_min_messages = error;\n")


class StorageError(RuntimeError):
    pass


class Database:
    def __init__(self, pg_bin, socket_dir, port, log_path=None):
        self.psql_bin = str(Path(pg_bin) / "psql")
        self.socket_dir, self.port, self.log_path = str(socket_dir), int(port), log_path

    def _argv(self, role):
        return [self.psql_bin, "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1",
                "-h", self.socket_dir, "-p", str(self.port), "-U", role, "-d", DATABASE, "-f", "-"]

    def run(self, sql, role=CHECKER, seconds=20, variables=None):
        """psql with the script on stdin; output bounded to MAX_OUTPUT bytes and `seconds`."""
        argv = self._argv(role)
        for key, value in (variables or {}).items():
            argv[1:1] = ["-v", f"{key}={value}"]
        with tempfile.TemporaryFile() as script, tempfile.TemporaryFile() as errors:
            script.write((PRELUDE + sql).encode())
            script.seek(0)
            proc = subprocess.Popen(argv, stdin=script, stdout=subprocess.PIPE, stderr=errors,
                                    env={"PATH": "/usr/bin:/bin", "LC_ALL": "C",
                                         "PGCONNECT_TIMEOUT": "5"}, start_new_session=True)
            out, end = bytearray(), time.monotonic() + seconds
            try:
                while True:
                    remaining = end - time.monotonic()
                    if remaining <= 0:
                        raise StorageError("trusted query timed out")
                    if not select.select([proc.stdout], [], [], remaining)[0]:
                        continue
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    out += chunk
                    if len(out) > MAX_OUTPUT:
                        raise StorageError("trusted query output too large")
                code = proc.wait(max(0.1, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise StorageError("trusted query timed out")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
            if code:
                errors.seek(0)
                first = errors.read(4096).decode("utf-8", "replace").strip().splitlines()[:1]
                raise StorageError("trusted query failed: " + (first[0][:120] if first else "?"))
        return out.decode("utf-8", "replace")

    def json(self, sql, role=CHECKER, variables=None):
        """sql must yield exactly one row with one json column."""
        out = self.run(f"SELECT coalesce(({sql}), 'null'::json)::text;", role,
                       variables=variables).strip()
        return json.loads(out) if out else None

    def admin(self, sql):
        return self.run(sql, ADMIN)

    def grant_checker(self, insert_tables=()):
        """SELECT on every table of every non-system schema; INSERT on the given tables."""
        inserts = "".join(
            f"IF to_regclass('public.{t}') IS NOT NULL THEN "
            f"EXECUTE 'GRANT INSERT ON public.{t} TO {CHECKER}'; END IF;\n" for t in insert_tables)
        self.admin(f"""DO $$
DECLARE s record;
BEGIN
  FOR s IN SELECT nspname FROM pg_catalog.pg_namespace
           WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
             AND nspname NOT LIKE 'pg_temp_%' AND nspname NOT LIKE 'pg_toast_temp_%' LOOP
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO {CHECKER}', s.nspname);
    EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO {CHECKER}', s.nspname);
  END LOOP;
  {inserts}
END $$;""")

    def user_tables(self):
        return self.json("""SELECT json_agg(json_build_array(n.nspname, c.relname))
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p', 'm')
              AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
              AND n.nspname NOT LIKE 'pg_temp_%'
            LIMIT 500""") or []

    def rows_containing(self, needles):
        """{schema.table: count} of rows whose full text form contains any needle."""
        found = {}
        for schema, table in self.user_tables():
            qualified = _ident(schema) + "." + _ident(table)
            conditions = " OR ".join(f"strpos(r::text, :'n{i}') > 0" for i in range(len(needles)))
            out = self.run(f"SELECT count(*) FROM {qualified} AS r WHERE {conditions};",
                           variables={f"n{i}": n for i, n in enumerate(needles)}).strip()
            if out and out != "0":
                found[f"{schema}.{table}"] = int(out)
        return found

    @contextmanager
    def held_lock(self, table, seconds=30):
        """Hold an ACCESS EXCLUSIVE lock on `table` (admin session) inside the block."""
        proc = subprocess.Popen(self._argv(ADMIN)[:-2], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                                start_new_session=True)
        try:
            proc.stdin.write((PRELUDE + f"BEGIN;\nLOCK TABLE {table} IN ACCESS EXCLUSIVE MODE;\n"
                              "SELECT 'verify-locked';\n").encode())
            proc.stdin.flush()
            end, seen = time.monotonic() + seconds, b""
            while b"verify-locked" not in seen:
                remaining = end - time.monotonic()
                if remaining <= 0 or not select.select([proc.stdout], [], [], remaining)[0]:
                    raise StorageError("could not take the table lock")
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    raise StorageError("lock session ended early")
                seen += chunk
            yield
        finally:
            try:
                proc.stdin.write(b"ROLLBACK;\n\\q\n")
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()

    # -------------------------------------------------- statement log (log_statement=all)
    def marker(self):
        token = "verify-marker-" + uuid.uuid4().hex
        self.run(f"SELECT '{token}';")
        return token

    def statements_between(self, begin, end, user, seconds=10):
        """Statement log lines by `user` between two marker statements."""
        deadline = time.monotonic() + seconds
        while True:
            with open(self.log_path, "rb") as log:
                log.seek(max(0, os.fstat(log.fileno()).st_size - (32 << 20)))
                data = log.read(32 << 20).decode("utf-8", "replace")
            a, b = data.find(begin), data.find(end)
            if a >= 0 and b > a:
                break
            if time.monotonic() > deadline:
                raise StorageError("statement log markers not found")
            time.sleep(0.2)
        window = data[data.find("\n", a) + 1:data.rfind("\n", 0, b)]
        tag = f" user={user} "
        return [line for line in window.splitlines()
                if tag in line and ("LOG:  statement:" in line or "LOG:  execute" in line)]


    def errors_after(self, begin, user, needle, seconds=5.0):
        """ERROR lines by `user` containing `needle`, logged after marker `begin`; polled
        until one appears or `seconds` pass. Returns the matching lines (maybe empty)."""
        deadline = time.monotonic() + max(0.0, seconds)
        tag = f" user={user} "
        while True:
            with open(self.log_path, "rb") as log:
                log.seek(max(0, os.fstat(log.fileno()).st_size - (32 << 20)))
                data = log.read(32 << 20).decode("utf-8", "replace")
            a = data.find(begin)
            if a >= 0:
                window = data[data.find("\n", a) + 1:]
                found = [line for line in window.splitlines()
                         if tag in line and "ERROR:" in line and needle in line]
                if found:
                    return found
            if time.monotonic() > deadline:
                return []
            time.sleep(0.1)


def _ident(name):
    return '"' + name.replace('"', '""') + '"'
