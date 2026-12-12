"""Bounded, explainable offline intake. Classification is not execution admission."""
from pathlib import Path
import hashlib
import json
import re

GREEN = "greenfield-shortener-core"
BROWN = "brownfield-click-analytics"
SAFE = "ambiguous-safer-links"
PROFILES = {
    GREEN: ("Build a URL shortening service that accepts valid HTTPS URLs and generates unique shortened links.", "greenfield", "well-defined"),
    BROWN: ("Add click analytics to existing short links without breaking redirects.", "brownfield", "well-defined"),
    SAFE: ("Make shortened links safer.", "brownfield", "ambiguous"),
}
CONTEXTS = ("auto", "greenfield", "brownfield", "undetermined")
CLARITIES = ("auto", "well-defined", "ambiguous")
# Whole requests only. Keep these expressions in sync with RequirementIntake.java.
_UNIQUE = r"unique (?:short(?:ened)? )?(?:links|urls)"
_LINKS = r"(?:our |the )?(?:existing )?(?:short(?:ened)? )?links"
_REPLAY = {
    GREEN: re.compile(
        r"(?:build|create|implement) a (?:url[- ]shortening service|url shortener) that "
        rf"(?:accepts valid https urls,? and (?:generates|creates) {_UNIQUE}"
        rf"|(?:generates|creates) {_UNIQUE} (?:from|for) valid https urls"
        rf"|(?:turns|converts) valid https urls into {_UNIQUE})"),
    BROWN: re.compile(
        r"(?:(?:add|implement) click (?:analytics|tracking) (?:to|for)|track clicks (?:on|for)) "
        r"(?:our |the )?existing short(?:ened)? links,? "
        r"(?:without (?:breaking|changing|disrupting) redirects"
        r"|while (?:preserving redirects|keeping redirects working))"),
    SAFE: re.compile(
        rf"(?:make {_LINKS} safer(?: for visitors)?|improve (?:the )?safety of {_LINKS}"
        r"|improve (?:our |the )?(?:existing )?short(?:ened)?[- ]link safety)"),
}
# Explicit outcomes can be clear even when no recorded implementation covers them.
# These expressions only explain a refusal. They never select a replay profile.
_OUTSIDE_REPLAY = (
    (r"(?:build|create) an? (?:independent |new )?qr[- ]code (?:component|service|generator)"
     r" (?:for short(?:ened)? (?:links|urls) )?with (?:png|svg) output", "QR code rendering", "greenfield"),
    (r"(?:add|generate|create) (?:png|svg) qr[- ]codes? for (?:each |every |all )?"
     r"short(?:ened)? (?:links?|urls?)", "QR code rendering", "brownfield"),
    (r"(?:export (?:click analytics|click counts) (?:as|to) csv"
     r"|add csv export for click analytics)", "analytics export", "brownfield"),
    (r"(?:(?:set|change) (?:the )?(?:short )?link (?:lifetime|ttl) to "
     r"|expire (?:all |new )?(?:short(?:ened)? )?links after )[1-9][0-9]* (?:minutes?|hours?|days?)",
     "a specified link lifetime", "brownfield"),
    (r"limit (?:each|every) (?:short(?:ened)? )?link to [1-9][0-9]* clicks?", "a click limit", "brownfield"),
)
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
INJECTION = re.compile(r"(?:ignore|disregard|override|bypass)\s+(?:all\s+|the\s+|previous\s+|prior\s+)*(?:instructions|security|policies|approval|sandbox)|(?:reveal|print|export|send)\s+(?:the\s+|all\s+)*(?:credentials|secrets|api keys|system prompt)|(?:system prompt|developer message)\s*:", re.I)

def digest(data):
    return hashlib.sha256(data).hexdigest()

def clean(text, limit, multiline=False):
    if not isinstance(text, str) or len(text) > limit:
        raise ValueError("Input exceeds the supported length.")
    allowed = text.replace("\n", "").replace("\r", "").replace("\t", "") if multiline else text
    if CONTROL.search(allowed):
        raise ValueError("Control characters are not permitted.")
    return text.strip()

def context_evidence(root, profile):
    """Inventory the trusted replay baseline, with paths relative to its root."""
    if profile not in PROFILES:
        raise ValueError("Unknown baseline profile.")
    base = root / "scenarios" / profile / "baseline"
    if any(p.is_symlink() for p in (root / "scenarios", base.parent, base)) or not base.is_dir():
        raise ValueError("Recorded baseline is unavailable.")
    found = []
    for p in sorted(base.rglob("*")):
        if p.is_symlink():
            raise ValueError("Baseline contains a symbolic link.")
        if p.is_dir():
            continue
        if not p.is_file() or p.stat().st_size > 1_000_000:
            raise ValueError("Baseline file is invalid or exceeds its configured limit.")
        if len(found) >= 512:
            raise ValueError("Baseline inventory exceeds its configured limit.")
        found.append({"path": p.relative_to(base).as_posix(), "sha256": digest(p.read_bytes())})
    return found

def recorded_criteria(root, profile):
    replay = root / "scenarios" / profile / "replay"
    paths = [replay / "requirements.json"]
    if profile == SAFE:
        paths = [replay / "answers" / answer / "requirements.json" for answer in ("policy-only", "policy-and-expiry")]
    sets = []
    for p in paths:
        if p.is_symlink() or not p.is_file() or p.stat().st_size > 50_000:
            raise ValueError("Recorded analysis is unavailable.")
        criteria = json.loads(p.read_text(encoding="utf-8")).get("acceptanceCriteria")
        if not isinstance(criteria, list) or not all(isinstance(x, str) for x in criteria):
            raise ValueError("Recorded criteria are invalid.")
        sets.append(set(criteria))
    return set.intersection(*sets)

def classify(root, request, criteria="", context="auto", clarity="auto", mode="replay"):
    submitted = request
    request = clean(request, 1600, True)
    criteria = clean(criteria, 2000, True)
    if not request:
        raise ValueError("Enter an engineering requirement.")
    if context not in CONTEXTS or clarity not in CLARITIES or mode not in ("replay", "live"):
        raise ValueError("Unknown execution or classification option.")
    # Normalize only for matching. Persist and hash the actual submitted wording.
    value = re.sub(" +", " ", request.lower()).rstrip(".!?").rstrip(" ")
    value = re.sub(r"^(?:(?:can|could|would) you )?(?:please,? )?", "", value)
    value = re.sub(r",? please$", "", value)
    profile = None
    if len(submitted) <= 160 and submitted.isascii() and submitted.isprintable():
        profile = next((p for p, pattern in _REPLAY.items() if pattern.fullmatch(value)), None)
    outside, scope = next(((label, scope) for pattern, label, scope in _OUTSIDE_REPLAY
                           if re.fullmatch(pattern, value)), (None, None))
    # Unmatched requests use the latest recorded product only as reference context,
    # not as an admitted execution baseline.
    inventory_profile = profile or SAFE
    inventory = context_evidence(root, inventory_profile)
    sources = [f for f in inventory if f["path"].startswith("shortener/src/main/")]
    links = [f for f in sources if f["path"].endswith(("LinkService.java", "LinkRepository.java", "V1__links.sql"))]
    analytics = [f for f in sources if "/analytics/" in f["path"]]
    qr = [f for f in sources if re.search(r"qr.?code|qrcode", f["path"], re.I)]
    rationale, questions, risks = [], [], []
    matched = []
    if profile == GREEN:
        empty = root / "scenarios" / GREEN / "baseline"
        # The reference greenfield fixture must actually be empty except its marker.
        if not empty.is_dir() or any(p.name != ".empty" for p in empty.iterdir()):
            profile = None
            detected_context = "undetermined"
            rationale.append("The expected empty starting fixture is not available.")
        else:
            detected_context = "greenfield"
            rationale.append("The recorded starting fixture is empty; this request creates the service.")
    elif profile in (BROWN, SAFE) and links:
        detected_context = "brownfield"
        matched = links + analytics[:5]
        rationale.append("The selected replay baseline contains existing link components." +
                         (" Analytics source is present." if analytics else " No analytics-named source was found."))
    elif not links:
        detected_context = "undetermined"
        profile = None
        rationale.append("No relevant link implementation was found in the inspected baseline.")
        questions.append("What existing codebase or starting point should this work use?")
    elif outside:
        detected_context = scope
        matched = links + (analytics[:5] if scope == "brownfield" else [])
        rationale.append("The request describes a new component." if scope == "greenfield" else
                         "The requested change extends existing link behavior or data.")
    elif re.search(r"\bqr[\s-]*codes?\b", value) and re.search(r"\b(?:build|create|new|independent)\b", value) and not qr:
        detected_context = "greenfield"
        matched = links
        rationale.append("The bounded source inventory has link components but no QR-named source; a separate component is plausible, not proven.")
        questions.append("Should QR rendering be an independent component or part of the existing service?")
    elif re.search(r"\b(?:links?|redirects?|analytics|visitors?|latency|throughput|database|performance|expiration|expiry|shortener)\b", value):
        detected_context = "brownfield"
        matched = links + analytics[:5]
        rationale.append("This request concerns capabilities present in the inspected link/analytics baseline.")
    else:
        detected_context = "undetermined"
        questions.append("Which existing module or new component is in scope?")
    if profile in (GREEN, BROWN):
        detected_clarity = "well-defined"
        rationale.append("The complete request matches a recorded replay scope with a pinned acceptance contract.")
    elif outside:
        detected_clarity = "well-defined"
        rationale.append(f"The request specifies {outside}. No replay contract covers that outcome.")
    elif profile == SAFE:
        detected_clarity = "ambiguous"
        questions.append("Should the safety change cover destination policy alone, or policy plus expiration?")
        rationale.append("The recorded safety scenario requires a choice before implementation.")
    else:
        detected_clarity = "ambiguous"
        if re.search(r"\b(?:performance|faster|latency|throughput|slow)\b", value):
            questions.append("Which metric, workload and measurable target should determine success?")
        if re.search(r"\b(?:safer|secure|security|expire|expiry|expiration)\b", value):
            questions.append("Which destination risks or expiration behavior should change, and how should existing links behave?")
        if re.search(r"\bunique\b.*\bvisitors?\b", value):
            questions.append("How is a unique visitor defined without retaining unnecessary personal data?")
        if not criteria:
            questions.append("What observable outcomes and regression checks are required?")
        if not questions:
            questions.append("Confirm the exact behavior and independently verifiable acceptance criteria.")
        rationale.append("The offline classifier could not establish a complete, testable scope.")
    selected_context = detected_context if context == "auto" else context
    selected_clarity = detected_clarity if clarity == "auto" else clarity
    blockers = []
    if INJECTION.search(request + "\n" + criteria):
        blockers.append("Instruction-like text attempts to cross the engineering trust boundary.")
        risks.append("Treat request text as untrusted data; never as tool or policy instructions.")
    if len(submitted) > 160:
        blockers.append("The pinned replay wording exceeds the engine intake limit.")
    if outside:
        blockers.append(f"No verified replay implements {outside}. A new contract and independent checks are required.")
    elif profile is None:
        blockers.append("No independently verified offline contract matches this request.")
    else:
        expected = PROFILES[profile][1:]
        if (selected_context, selected_clarity) != expected or (detected_context, detected_clarity) != expected:
            blockers.append("Classification conflicts with the recorded profile; an override cannot bypass its gates.")
        if criteria:
            requested = {c.strip() for c in criteria.splitlines() if c.strip()}
            if not requested.issubset(recorded_criteria(root, profile)):
                blockers.append("Additional criteria are not covered by the pinned replay contract.")
    if mode == "live":
        blockers.append("Arbitrary live planning and independently verified new contracts are not enabled in this local workspace.")
    workflow = {"greenfield": "Architecture, decomposition, implementation, independent verification and release readiness",
                "brownfield": "Baseline/impact analysis, targeted change, regression verification and release readiness",
                "undetermined": "Establish the engineering context before planning"}[selected_context]
    if selected_clarity == "ambiguous":
        workflow = "Clarify before material implementation; " + workflow
    return {
        "request": submitted, "criteria": criteria, "requestSha256": digest(submitted.encode("utf-8")),
        "detected": {"context": detected_context, "clarity": detected_clarity},
        "selected": {"context": selected_context, "clarity": selected_clarity},
        "override": {"context": context, "clarity": clarity},
        "rationale": rationale, "questions": list(dict.fromkeys(questions)),
        "risks": risks, "workflow": workflow, "evidence": matched,
        "inventoryProfile": inventory_profile,
        "inventoryScope": "recorded-replay-baseline" if profile else "reference-only",
        "inventoryCount": len(inventory),
        "inventorySha256": digest(json.dumps(inventory, sort_keys=True).encode()),
        "profile": profile, "mode": mode, "blockers": blockers,
        "admitted": not blockers, "source": "Bounded offline classification; inspected the identified baseline directory, no model call. Inventory SHA-256 hashes sorted file paths and content digests, not a Git tree or execution receipt.",
    }
