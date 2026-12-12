"""Single-host testing ledger. No network, credentials or public endpoint.

All amounts are integer microdollars. Only trusted backend code may grant a
run, price a request, reconcile final charges or operate the shutdown switch.
"""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from uuid import UUID

CAP = 20_000_000


class Blocked(Exception):
    pass


def amount(value, minimum=0, maximum=CAP):
    if type(value) is not int or not minimum <= value <= maximum:
        raise Blocked("invalid limit or charge")
    return value


def identity(value):
    if type(value) is not UUID or not value.int:
        raise Blocked("expected internal identifier")
    return str(value)


class TestingBudget:
    def __init__(self, path):
        self.path = Path(path).resolve()

    def initialize(self, prior_exposure, user_limit):
        """Operator bootstrap only. Include prior and infrastructure liabilities."""
        amount(prior_exposure)
        amount(user_limit, 1)
        with self.path.open("xb"):
            pass
        with self.transaction() as db:
            db.execute("""CREATE TABLE policy (
                id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL,
                prior INTEGER NOT NULL, quota INTEGER NOT NULL) STRICT""")
            db.execute("INSERT INTO policy VALUES (1,0,?,?)", (prior_exposure, user_limit))
            db.execute("""CREATE TABLE grant_run (
                run TEXT PRIMARY KEY, actor TEXT NOT NULL, ceiling INTEGER NOT NULL,
                requests INTEGER NOT NULL, expires INTEGER NOT NULL) STRICT""")
            db.execute("""CREATE TABLE charge (
                ticket TEXT PRIMARY KEY, run TEXT REFERENCES grant_run(run),
                reserved INTEGER NOT NULL, final INTEGER) STRICT""")

    @contextmanager
    def transaction(self):
        # Never silently recreate a missing ledger. Serialize the read and write.
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                                     isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()

    def enable(self, enabled):
        if type(enabled) is not bool:
            raise Blocked("expected boolean")
        with self.transaction() as db:
            db.execute("UPDATE policy SET enabled=? WHERE id=1", (enabled,))

    def grant(self, actor, run, ceiling, requests, expires):
        with self.transaction() as db:
            db.execute("INSERT INTO grant_run VALUES (?,?,?,?,?)",
                       (identity(run), identity(actor), amount(ceiling, 1),
                        amount(requests, 1, 1), amount(expires, 1, 2**63 - 1)))

    def reserve(self, ticket, worst_case, *, actor, run):
        self._reserve(ticket, worst_case, identity(actor), identity(run))

    def reserve_infrastructure(self, ticket, worst_case):
        self._reserve(ticket, worst_case, None, None)

    def _reserve(self, ticket, worst_case, actor, run):
        amount(worst_case, 1)
        with self.transaction() as db:
            enabled, prior, quota = db.execute(
                "SELECT enabled,prior,quota FROM policy WHERE id=1").fetchone()
            billed, held, overrun = self._totals(db)
            if enabled != 1 or overrun or prior + billed + held + worst_case > CAP:
                raise Blocked("testing unavailable")
            if run is not None:
                grant = db.execute("""
                    SELECT ceiling,requests FROM grant_run
                    WHERE run=? AND actor=? AND expires>unixepoch()""",
                    (run, actor)).fetchone()
                spent, count = db.execute("""
                    SELECT coalesce(sum(coalesce(final,reserved)),0),
                           count(*) FILTER (WHERE run=?)
                    FROM charge JOIN grant_run USING(run) WHERE actor=?""",
                    (run, actor)).fetchone()
                if (not grant or worst_case > grant[0] or count >= grant[1]
                        or spent + worst_case > quota):
                    raise Blocked("run or account limit")
            db.execute("INSERT INTO charge VALUES (?,?,?,NULL)",
                       (identity(ticket), run, worst_case))

    def settle(self, ticket, actual):
        """Unknown costs stay reserved. Overruns latch the ledger closed."""
        amount(actual, 0, 2**63 - 1)
        with self.transaction() as db:
            changed = db.execute("""
                UPDATE charge SET final=? WHERE ticket=? AND final IS NULL""",
                (actual, identity(ticket))).rowcount
            if changed != 1:
                raise Blocked("unknown or settled ticket")

    @staticmethod
    def _totals(db):
        # Sum in Python so even multiple out-of-range invoices stay reportable.
        billed = held = overruns = 0
        for reserved, final in db.execute("SELECT reserved,final FROM charge"):
            if final is None:
                held += reserved
            else:
                billed += final
                overruns += final > reserved
        return billed, held, overruns

    def report(self):
        with self.transaction() as db:
            prior, enabled = db.execute("SELECT prior,enabled FROM policy WHERE id=1").fetchone()
            billed, held, overruns = self._totals(db)
            return dict(prior=prior, billed=billed, held=held, overruns=overruns,
                        enabled=bool(enabled and not overruns),
                        remaining=max(0, CAP - prior - billed - held))
