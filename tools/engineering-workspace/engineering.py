"""Authenticated proposal actions. Only the trusted runtime can supply a provider."""
from dataclasses import asdict
from hashlib import sha256
import time
from uuid import UUID

import candidate
from governance import Governance, canonical, require, reviewer_request, REVIEWER_REQUEST
import reviewer_ai
import offline_features
import features
from novel_analysis import Analysis
from proposal_gate import Request
from testing_budget import Blocked


def _scope(row):
    """Criteria are populated only by the server's clarify/replan actions."""
    requirement, items = row["requirement"], row["criteria"]
    if len(items) == 2 and items[0].startswith("Clarification of "):
        return candidate.clarified(requirement, items[1]), None
    if len(items) == 1 and items[0].startswith("Local replan of "):
        return requirement, items[0].removeprefix("Local replan of ")
    return requirement, None


class Engineering:
    def __init__(self, root, accounts, provider=None, *, lifecycle=None, active_demo=None, reviewer_ai_enabled=False):
        self.reviewer_ai = reviewer_ai_enabled
        self.lifecycle = lifecycle
        self.active_demo = active_demo
        self.root = root
        self.journal = Governance(accounts, current_inputs=lambda evidence: candidate.current_inputs(root, evidence))
        self.provider = provider

    def _quote(self, sid, row):
        if reviewer_request(row):
            return reviewer_ai.quote(self, sid, row)
        baseline = candidate.baseline_sha256(self.root)
        if row["mode"] == "personal":
            with self.journal._authenticated(sid) as (db, actor):
                require(actor == row["actor"] and self.active_demo is not None)
                active = self.active_demo(db, actor)
            scope, _ = _scope(row)
            preview = offline_features.preview(scope)
            if preview:
                preview["currentPolicy"] = dict(minutes=active["minutes"], capacity=active["capacity"])
                previous = active.get("program")
                if features.same_rules(preview["program"], previous):
                    preview["status"] = "unchanged"
                elif previous and active.get("active"):
                    # Only the actor who owns the active revision sees its expressions.
                    preview["activeRules"] = {k: previous[k] for k in ("field", "rules")}
            else:
                preview = candidate.local_preview(scope, (active["minutes"], active["capacity"]))
                if preview["status"] == "proposed" and features.depends_on_defaults(active.get("program")):
                    preview["status"] = "conflict"
            inputs = candidate.preview_inputs(self.root)
            material = ["personal-v2", row["id"], row["revision"], actor, row["requirement"],
                        row["criteria"], baseline, active["generation"], inputs, preview]
            digest = sha256(canonical(material).encode()).hexdigest()
            return None, dict(digest=digest, ceiling=0, baseline=baseline, model=None,
                              preview=preview, inputs=inputs, generation=active["generation"],
                              inherited=active.get("program"))
        if row["mode"] == "local":
            # Domain separation prevents a local decision from funding a model call.
            material = [row["id"], str(row["revision"]), row["actor"], baseline,
                        row["requirement"], *row["criteria"]]
            digest = sha256((row["mode"] + "-v1\0" + "\0".join(material)).encode()).hexdigest()
            return None, dict(digest=digest, ceiling=0, baseline=baseline, model=None)
        if row["mode"] != "anthropic" or self.provider is None:
            raise Blocked("no trusted runtime")
        request = Request(UUID(row["actor"]), UUID(row["id"]), row["revision"],
                          self.provider.pricing.model, row["requirement"], tuple(row["criteria"]),
                          baseline, 2048, link_policy=True)
        return request, dict(digest=request.digest(), ceiling=self.provider.quote(request),
                             baseline=baseline, model=request.model)

    def view(self, sid, key):
        row = self.journal.get(sid, key)
        row["reviewerAI"] = reviewer_request(row)
        if row["reviewerAI"] and row["evidence"] and not row["evidence"]["verified"]:
            reason = reviewer_ai.repair_reason(self, sid, row)
            if reason:
                row["repairReason"] = reason
        if (row["reviewerAI"] and row["valid"] and not row["technicalApproved"]
                and not row["rejectedAt"] and reviewer_ai.eligible(row["evidence"])):
            with self.journal._authenticated(sid) as (db, actor):
                row["releaseReady"] = (self.reviewer_ai and actor == row["actor"]
                                       and self.active_demo(db, actor)["generation"] == row["evidence"]["generation"])
        row["quote"] = None
        row["preview"] = None
        started = row["requestDigest"] if row["mode"] == "personal" else row["providerOwner"]
        if row["valid"] and not started:
            try:
                _, quote = self._quote(sid, row)
                if row["requestDigest"] in (None, quote["digest"]):
                    row["preview"] = quote.get("preview")
                    if quote.get("interpretation"):
                        row["interpretation"] = quote["interpretation"]
                    row["quote"] = {k: quote[k] for k in ("digest", "ceiling", "baseline", "model")}
            except Exception:
                # A stale price or unavailable source never hides the stored record.
                pass
        return row

    def _analyze(self, sid, row, data, request, quote, *, run=False):
        g = self.journal
        key, rev, digest = row["id"], row["revision"], quote["digest"]
        require(type(data["ceiling"]) is int and data["ceiling"] == quote["ceiling"])
        require(data["mode"] == row["mode"])
        # Authorization is committed once. A crash before admission or receipt
        # requires explicit reconciliation. Never replay the browser command.
        if request is not None:
            expires = (self.lifecycle.dispatch_expiry() if self.lifecycle is not None
                       else int(time.time()) + 120)
        current = candidate.DEFAULTS
        if row["mode"] == "personal":
            require(request is None and quote["ceiling"] == 0)
            before = quote["preview"]["currentPolicy"]
            current = before["minutes"], before["capacity"]
            g.begin_personal(sid, key, rev, digest, run=run)
        else:
            authorized = g.authorize(sid, key, rev, digest)
        usage = None
        scope, repair_of = _scope(row)
        if request is None:
            analysis = candidate.local_analysis(scope, digest, current=current)
        else:
            def authorize_claim(claim):
                # Recheck after federation and TLS. Hold the account transaction
                # only through the ledger commit, never through network I/O.
                with g._action(sid, key, rev, "owner") as (_, current):
                    require(current["requestDigest"] == digest and current["mode"] == "anthropic")
                    require(current["providerOwner"] == authorized["providerOwner"])
                    require(candidate.baseline_sha256(self.root) == quote["baseline"])
                    if self.lifecycle is None:
                        claim()
                    else:
                        self.lifecycle.admit(claim)

            try:
                result = self.provider.dispatch(request, UUID(authorized["providerOwner"]),
                                                digest, quote["ceiling"], expires,
                                                authorize_claim=authorize_claim)
                msg = result.message
                analysis = msg.analysis
                require(analysis.link_policy is True)
                require(result.request_sha256 == digest == analysis.request_sha256)
                require(result.body_sha256 == sha256(request.body()).hexdigest())
                require(msg.model == request.model and result.reserved_microdollars == quote["ceiling"])
                usage = dict(ticket=str(result.ticket), model=msg.model, body=result.body_sha256,
                             envelope=msg.envelope_sha256, reserved=result.reserved_microdollars,
                             inputTokens=msg.reported_input_tokens, outputTokens=msg.reported_output_tokens)
            except Exception:
                raise RuntimeError("No verified receipt. Reconcile before continuing.") from None
        require(candidate.baseline_sha256(self.root) == quote["baseline"])
        plan = candidate.propose(self.root, UUID(key), rev, scope, analysis,
                                 repair_of=repair_of, current=current)
        evidence = dict(analysis=asdict(analysis), proposal=plan, usage=usage,
                        baseline=quote["baseline"], verified=False)
        if row["mode"] == "personal":
            if plan["status"] == "proposed":
                require(plan["inputs"] == quote["inputs"] and
                        all(plan[k] == quote["preview"][k] for k in ("status", "policy", "criteria")))
            evidence["preview"] = quote["preview"]
            if quote.get("inherited"):
                evidence["inheritedProgram"] = quote["inherited"]
        return g.record(key, rev, digest, evidence)

    def _verify(self, row):
        key, rev, evidence = row["id"], row["revision"], row["evidence"]
        # The journal exposes a personal revision only to its authenticated actor.
        require((row["mode"] == "personal" or row["isOwner"]) and row["accepted"]
                and "verification" not in evidence)
        fields = evidence["analysis"].copy()
        for name in ("questions", "proposed_criteria", "assumptions"):
            fields[name] = tuple(fields.get(name, ()))
        scope, repair_of = _scope(row)
        current = candidate.DEFAULTS
        if row["mode"] == "personal" and "preview" in evidence:
            before = evidence["preview"]["currentPolicy"]
            current = before["minutes"], before["capacity"]
        result = candidate.verify(self.root, UUID(key), rev, scope, Analysis(**fields),
                                  evidence["proposal"]["binding"], repair_of=repair_of, current=current)
        verified = result["status"] == "verified"
        if verified:
            require(result["passed"] == ["compile", "contract"])
            require(all(result[k] == evidence["proposal"][k] for k in
                        ("binding", "candidateSha256", "contractSha256", "patchSha256")))
        return self.journal.record(key, rev, row["requestDigest"],
                            {**evidence, "verification": result, "verified": verified,
                             "candidateSha256": result.get("candidateSha256")}, row["evidenceDigest"])

    def act(self, sid, data):
        """Called under the single platform's command lock. No caller-provided evidence."""
        g = self.journal
        action = data["action"]
        fields = {
            "create": {"requirement", "mode"}, "revise": {"requirement", "mode"},
            "clarify": {"digest", "answer"}, "replan": {"digest"}, "run": {"digest"}, "run-live": {"digest", "ceiling", "model"},
            "repair-live": {"digest"},
            "assign": {"username"}, "review": {"digest"}, "analyze": {"digest", "ceiling", "mode"},
            "reject": {"digest", "stage"}, "accept": {"digest"}, "verify": {"digest"}, "technical": {"digest"}, "owner": {"digest"}
        }
        target = set() if action == "create" else {"id", "revision"}
        require(type(action) is str and action in fields and set(data) == {"action"} | target | fields[action])
        if action in ("create", "revise"):
            if data["mode"] == "reviewer-ai":
                with g._authenticated(sid) as (db, actor):
                    g.accounts.require_admin(db, actor)
                    require(g.accounts.single_account(db))
                args = (data["requirement"], (REVIEWER_REQUEST,), "personal")
                row = (g.create(sid, *args) if action == "create" else
                       g.revise(sid, data["id"], data["revision"], *args))
                return self.view(sid, row["id"])
            require(data["mode"] in ("local", "personal") or data["mode"] == "anthropic" and self.provider is not None)
            args = (data["requirement"], (), data["mode"])
            row = (g.create(sid, *args) if action == "create" else
                   g.revise(sid, data["id"], data["revision"], *args))
            return self.view(sid, row["id"])
        key, rev = data["id"], data["revision"]
        if action == "repair-live":
            return reviewer_ai.repair(self, sid, key, rev, data["digest"])
        row = g.get(sid, key)
        require(not row["rejectedAt"] and row["valid"] and type(rev) is int and row["revision"] == rev)
        if reviewer_request(row):
            if action == "run-live":
                return reviewer_ai.run(self, sid, row, data)
            require(action == "clarify" and row["evidence"] and row["evidenceDigest"] == data["digest"])
            # Every answer set creates a new quoted revision. Never auto-dispatch.
            proposal = row["evidence"]["proposal"]
            require(proposal["status"] == "clarification" and rev < 5)
            questions = proposal["questions"]
            answers = [data["answer"]] if type(data["answer"]) is str else data["answer"]
            require(type(answers) is list and 1 <= len(questions) == len(answers) <= 4
                    and all(type(a) is str and a.strip() for a in answers))
            additions = [f"{q} — {a.strip()}" for q, a in zip(questions, answers)]
            require(all(len(a) <= 400 for a in additions) and len(additions) + len(row["criteria"]) <= 9)
            g.revise(sid, key, rev, row["requirement"], (*row["criteria"], *additions), "personal")
            return self.view(sid, key)
        require(action != "run-live")
        if action == "assign":
            g.assign(sid, key, rev, data["username"])
        elif action in ("run", "review", "analyze") or (action == "clarify" and not row["evidence"]):
            if action in ("run", "clarify"):
                require(row["mode"] == "personal" and row["requestDigest"] is None)
            try:
                request, quote = self._quote(sid, row)
            except Exception:
                raise ValueError("Quote unavailable") from None
            require(data["digest"] == quote["digest"])
            if row["mode"] == "personal":
                require(quote["preview"]["status"] not in ("conflict", "unchanged"))
            if row["mode"] == "personal" and quote["preview"]["status"] == "rules":
                require(action == "run" and not reviewer_request(row))
                draft = quote["preview"]
                analysis = Analysis(quote["digest"], candidate._binding(draft), "brownfield",
                                    "well-defined", draft["summary"], (), tuple(draft["criteria"]),
                                    program=canonical(draft["program"]))
                g.begin_personal(sid, key, rev, quote["digest"], run=True)

                def check(db, current):
                    state = self.active_demo(db, current["actor"])
                    require(current["requestDigest"] == quote["digest"] and
                            state["generation"] == quote["generation"] and
                            candidate.preview_inputs(self.root) == quote["inputs"])

                return reviewer_ai.verify_program(self, sid, row, quote, analysis, None, check)
            if action == "run":
                require(quote["preview"]["status"] == "proposed")
                plan = self._analyze(sid, row, dict(ceiling=0, mode="personal"), request, quote, run=True)
                require(plan["evidence"]["proposal"]["status"] == "proposed")
                accepted = g.accept(sid, key, rev, plan["evidenceDigest"])
                result = self._verify(accepted)
                if result["evidence"]["verified"]:
                    # Revalidate the session, policy generation and all inputs after isolation.
                    require(self._quote(sid, row)[1]["digest"] == quote["digest"])
                    g.approve(sid, key, rev, result["evidenceDigest"], "technical")
            elif action == "clarify":
                require(quote["preview"]["status"] == "clarification")
                g.revise(sid, key, rev, row["requirement"],
                         ("Clarification of " + data["digest"], data["answer"]), row["mode"])
            elif action == "review":
                g.review(sid, key, rev, quote["digest"])
            else:
                self._analyze(sid, row, data, request, quote)
        else:
            evidence = row["evidence"]
            require(evidence and row["evidenceDigest"] == data["digest"])
            if action == "clarify":
                require(evidence["proposal"]["status"] == "clarification")
                # Keep model text out of future requests. Bind the prior questions
                # by digest and disclose only the submitter-authored clarification.
                g.revise(sid, key, rev, row["requirement"],
                         ("Clarification of " + data["digest"], data["answer"]), row["mode"])
                return self.view(sid, key)
            require(evidence["proposal"]["status"] == "proposed")
            require(evidence["baseline"] == candidate.baseline_sha256(self.root))
            if action == "replan":
                failed = evidence.get("verification", {})
                scope, previous = _scope(row)
                require(previous is None and failed.get("replanAvailable") is True
                        and failed["status"] == "failed" and failed["passed"] == ["compile"])
                mode = "personal" if row["mode"] == "personal" else "local"
                g.revise(sid, key, rev, scope, ("Local replan of " + data["digest"],), mode)
            elif action == "reject":
                g.reject(sid, key, rev, data["digest"], data["stage"])
            elif action == "accept":
                g.accept(sid, key, rev, data["digest"])
            elif action == "verify":
                self._verify(row)
            else:
                g.approve(sid, key, rev, data["digest"], action)
        return self.view(sid, key)
