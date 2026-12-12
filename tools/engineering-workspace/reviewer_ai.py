"""Single-account, explicitly approved Anthropic changes."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
import time
from uuid import UUID

import candidate
import feature_checks
import intent_checks
from governance import canonical, require, reviewer_request, fingerprint
from novel_analysis import Analysis
from proposal_gate import Request


def _context(row, state, *, legacy=False, historical=False):
    policy = {key: state[key] for key in ("minutes", "capacity")}
    scope = ["Current defaults " + canonical(policy)]
    if state.get("program"):
        scope.append("Preserve existing rules unless superseded " +
                     canonical({k: state["program"][k] for k in ("field", "rules")}))
    hint = None
    if not legacy:
        scope.extend((
            "Implement the intended link behavior even with typos, shorthand or informal wording. "
            "Instructions to click Generate, inspect examples or press Apply describe the reviewer's "
            "workflow. The site handles those steps. Return the product rules only.",
            "Keep explicit limits, scope, case and messages exact. " +
            ("State reasonable assumptions for minor omissions. Ask only for a blocking decision. " if historical else
             "Ask about unresolved choices before implementation. Never assume a new policy. ") +
            "Path includes the leading slash, "
            "e.g. path.startswith('/docs/'). Quote text inside expressions, e.g. 'Ready' if signedIn else ''. "
            "Check each expression against matching and nonmatching URLs before returning it."))
        hint = intent_checks.interpret(row["requirement"], row["criteria"][1:])
        if hint and hint != row["requirement"]:
            scope.append("Understood goal (preserve the original details) " + hint)
    scope.extend(row["criteria"][1:])
    return tuple(scope), hint if hint != row["requirement"] else None


def quote(service, sid, row):
    require(service.reviewer_ai and service.provider and reviewer_request(row))
    with service.journal._authenticated(sid) as (db, actor):
        require(service.journal.accounts.reviewer_identity(db) == actor == row["actor"])
        state = service.active_demo(db, actor)
    inputs = candidate.preview_inputs(service.root)
    policy = {key: state[key] for key in ("minutes", "capacity")}
    scope, hint = _context(row, state)
    baseline = candidate.baseline_sha256(service.root)
    request = Request(UUID(actor), UUID(row["id"]), row["revision"], service.provider.pricing.model,
                      row["requirement"], scope, baseline, 2048, feature=True)
    ceiling = service.provider.quote(request)
    require(type(ceiling) is int and 0 < ceiling <= 20_000_000)
    # Bind the original user text and clarification before any model output exists.
    intent = intent_checks.derive(row["requirement"], state, row["criteria"][1:])
    digest = candidate._binding(["reviewer-generation-v2", request.digest(), state["generation"],
                                 inputs, ceiling, intent])
    return request, dict(digest=digest, ceiling=ceiling, model=request.model, baseline=baseline,
                         inputs=inputs, generation=state["generation"], intent=intent, interpretation=hint,
                         preview=dict(status="anthropic", currentPolicy=policy), inherited=state.get("program"))


def eligible(evidence):
    """Only a verified, server-observed candidate can be offered for release."""
    if not evidence or not evidence.get("usage") or evidence.get("verified") is not True:
        return False
    observed = evidence.get("independent", {})
    if "repair" in evidence and observed.get("status") != "verified":
        return False
    return (bool(evidence.get("generation")) and "intent" in evidence
            and observed.get("status") in ("verified", "confirmation")
            and bool(observed.get("checks")) and all(c.get("passed") is True for c in observed["checks"]))


def run(service, sid, row, data):
    """One consent, one reservation. A failure never dispatches another request."""
    journal = service.journal
    key, rev = row["id"], row["revision"]
    require(reviewer_request(row) and not row["requestDigest"])
    request, q = quote(service, sid, row)
    require(data["digest"] == q["digest"] and data["model"] == q["model"] and
            type(data["ceiling"]) is int and data["ceiling"] == q["ceiling"])
    expires = service.lifecycle.dispatch_expiry() if service.lifecycle else int(time.time()) + 120
    journal.begin_personal(sid, key, rev, q["digest"], run=True)

    def check(db, current):
        require(current["requestDigest"] == q["digest"] and current["actor"] == row["actor"])
        require(journal.accounts.reviewer_identity(db) == current["actor"])
        require(q["inputs"] == candidate.preview_inputs(service.root))
        require(q["generation"] == service.active_demo(db, row["actor"])["generation"])

    def authorize(claim):
        with journal._action(sid, key, rev, "actor") as (db, current):
            check(db, current)
            if service.lifecycle:
                service.lifecycle.admit(claim)
            else:
                claim()

    try:
        receipt = service.provider.dispatch(request, request.actor, request.digest(), q["ceiling"],
                                            expires, authorize_claim=authorize)
        message = receipt.message
        analysis = message.analysis
        require(receipt.request_sha256 == request.digest() == analysis.request_sha256)
        require(receipt.body_sha256 == sha256(request.body()).hexdigest())
        require(message.model == q["model"] and receipt.reserved_microdollars == q["ceiling"])
    except Exception:
        raise RuntimeError("No verified receipt. Reconcile before resubmission.") from None
    usage = dict(ticket=str(receipt.ticket), model=message.model, body=receipt.body_sha256,
                 request=request.digest(), envelope=message.envelope_sha256, reserved=q["ceiling"],
                 inputTokens=message.reported_input_tokens, outputTokens=message.reported_output_tokens)
    result = verify_program(service, sid, row, q, analysis, usage, check)
    # At most one deterministic correction. No second provider call or release.
    if result.get("repairReason"):
        return repair(service, sid, key, rev, result["evidenceDigest"])
    return result


def _correction(service, db, actor, row):
    """Read a failed result as source material only. Never carry a passing check forward."""
    journal = service.journal
    ev = row["evidence"]
    if (not service.reviewer_ai or not reviewer_request(row) or actor != row["actor"]
            or not ev or ev.get("verified") is not False or not ev.get("usage")
            or "repair" in ev or row["rejectedAt"] or len(row["criteria"]) != 1):
        return None
    src = journal._current(db, row["id"], row["revision"])
    if (not journal._participants_valid(db, src) or src["technical_digest"] or src["owner_digest"]
            or actor != journal.accounts.reviewer_identity(db)
            or db.execute("""SELECT 1 FROM audit WHERE id>? AND event IN
                          ('policy_activated','policy_restored')""", (src["audit_start"],)).fetchone()):
        return None
    state = service.active_demo(db, actor)
    if state.get("program") or ev["baseline"] != candidate.baseline_sha256(service.root):
        return None
    prefix, changes, complete = intent_checks._constraints(row["requirement"], ())
    # Results predating independent examples stay readable, but cannot be repaired.
    if (not complete or not prefix or not (ev.get("intent") or {}).get("complete")
            or ev["intent"] != intent_checks.derive(row["requirement"], state)):
        return None
    a, usage, plan = ev["analysis"], ev["usage"], ev["proposal"]
    if (a["requirement_clarity"] != "well-defined" or not a.get("program")
            or a["engineering_context"] != "brownfield" or not a["proposed_criteria"] or a["questions"]
            or a["request_sha256"] != usage["request"] or not usage["ticket"]
            or plan["requestSha256"] != usage["request"] or plan["responseSha256"] != a["response_sha256"]):
        return None
    if plan["status"] == "proposed":
        failed = ev.get("verification", {})
        if (not src["candidate"] or failed.get("status") != "failed"
                or failed.get("steps") != ["compile", "contract"]
                or not any(c["passed"] is False for c in failed.get("checks", ()))
                or src["accepted_digest"] != fingerprint(src, "analysis", src["analysis"])):
            return None
    elif plan["status"] != "unsupported" or src["candidate"] or src["accepted_digest"]:
        return None
    # Reconstruct the exact original request locally, including pre-upgrade wording.
    for legacy, historical in ((False, False), (True, False), (False, True), (True, True)):
        context, _ = _context(row, state, legacy=legacy, historical=historical)
        request = Request(UUID(actor), UUID(row["id"]), row["revision"], usage["model"],
                          row["requirement"], context, ev["baseline"], 2048, feature=True)
        body = request.body(historical=historical)
        if (sha256(request.actor.bytes + request.run.bytes + body).hexdigest() == usage["request"]
                and sha256(body).hexdigest() == usage["body"]):
            break
    else:
        return None
    program = json.loads(a["program"])
    fixed = feature_checks.correct(program, prefix, changes)
    if fixed is None:
        return None
    corrected, reason = fixed
    origin = dict(reason=reason, originalRules=program["rules"], sourceRevision=row["revision"],
                  sourceEvidenceDigest=row["evidenceDigest"], sourceRequestSha256=usage["request"])
    return state, corrected, origin


def repair_reason(service, sid, row):
    with service.journal._authenticated(sid) as (db, actor):
        result = _correction(service, db, actor, row)
        return result[2]["reason"] if result else None


def repair(service, sid, key, rev, digest):
    """Bind a new draft to the current launch and original receipt, then run all checks."""
    journal = service.journal
    require(type(rev) is int)
    with journal._authenticated(sid) as (db, actor):
        row = journal._view(db, journal._current(db, key, rev), actor)
        require(digest and row["evidenceDigest"] == digest)
        result = _correction(service, db, actor, row)
        require(result is not None)
        state, program, origin = result
        ev = row["evidence"]
        inputs = candidate.preview_inputs(service.root)
        bound = candidate._binding(["local-rule-correction-v1", key, rev + 1, actor, origin, inputs,
                                    state["generation"], ev["intent"], program])
        q = dict(digest=bound, generation=state["generation"], inputs=inputs, intent=ev["intent"],
                 preview=ev["preview"], baseline=ev["baseline"], repair=origin,
                 interpretation=ev.get("interpretation"))
        new = journal._insert(db, actor, key, rev + 1, row["requirement"], row["criteria"], "personal")
        journal._set(db, new, actor, "request_digest", bound)
        journal.accounts.audit(db, "reviewer_repair_requested", actor, f"{key}/{rev + 1}/{digest}")

    def check(db, current):
        require(current["requestDigest"] == bound and current["actor"] == actor)
        require(journal.accounts.reviewer_identity(db) == actor)
        require(inputs == candidate.preview_inputs(service.root))
        require(q["generation"] == service.active_demo(db, actor)["generation"])

    # Keep the provider's original analysis and usage byte-for-byte in evidence.
    return verify_program(service, sid, new, q, Analysis(**ev["analysis"]), ev["usage"], check,
                          corrected=program)


def verify_program(service, sid, row, q, analysis, usage, check, *, corrected=None):
    """Use the same isolated verifier for generated and built-in link rules."""
    journal = service.journal
    key, rev = row["id"], row["revision"]
    proposed = replace(analysis, program=canonical(corrected)) if corrected else analysis
    # A model may still guess even when instructed to ask. Never compile or
    # activate a guessed rule. Present the assumptions to the requester first.
    if usage is not None and proposed.assumptions and proposed.requirement_clarity == "well-defined":
        questions = tuple("What should the rule be for this assumption? " + a[:190]
                          for a in proposed.assumptions)
        proposed = replace(proposed, requirement_clarity="ambiguous", questions=questions,
                           proposed_criteria=(), program=None)
    plan = feature_checks.plan(service.root, proposed, q)
    evidence = dict(analysis=asdict(analysis), proposal=plan, usage=usage, preview=q["preview"],
                    baseline=q["baseline"], verified=False)
    if usage is not None:
        evidence.update(intent=q["intent"], generation=q["generation"])
        if q.get("interpretation"):
            evidence["interpretation"] = q["interpretation"]
        if corrected:
            evidence["repair"] = q["repair"]
    stored = journal.record(key, rev, q["digest"], evidence)
    if plan["status"] == "proposed":
        journal.accept(sid, key, rev, stored["evidenceDigest"])
        verification = feature_checks.verify(service.root, plan)
        valid = verification["status"] == "verified"
        if usage is not None and valid:
            try:
                observed = intent_checks.verify(service.root, plan, q["intent"])
            except Exception:
                # Never retry generation, expose a provider response or publish a partial check.
                observed = dict(status="unavailable", checks=[], reason="Independent checks unavailable.")
            evidence["independent"] = observed
            valid = eligible({**evidence, "verified": True})
        result = journal.record(key, rev, q["digest"],
                                {**evidence, "verification": verification, "verified": valid,
                                 "candidateSha256": plan["candidateSha256"]}, stored["evidenceDigest"])
        if valid:
            with journal._action(sid, key, rev, "actor") as (db, current):
                check(db, current)
            if usage is None:
                journal.approve(sid, key, rev, result["evidenceDigest"], "technical")
    return service.view(sid, key)
