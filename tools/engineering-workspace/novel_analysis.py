"""Bounded, untrusted requirement analysis. No transport or execution authority."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import unicodedata


class InvalidAnalysis(ValueError):
    """Safe diagnostic: never include model text or parser excerpts."""


@dataclass(frozen=True)
class Analysis:
    request_sha256: str
    response_sha256: str
    engineering_context: str
    requirement_clarity: str
    summary: str
    questions: tuple[str, ...]
    proposed_criteria: tuple[str, ...]
    minutes: int | None = None
    capacity: int | None = None
    link_policy: bool = False
    program: str | None = None
    assumptions: tuple[str, ...] = ()


def _invalid():
    return InvalidAnalysis("invalid untrusted requirement analysis")


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise _invalid()
        obj[key] = value
    return obj


def _text(value, limit, *, allow_blank=False):
    if (type(value) is not str or not allow_blank and not value.strip() or len(value) > limit
            or any(unicodedata.category(c).startswith("C") for c in value)):
        raise _invalid()
    return value


def _items(value, count):
    if type(value) is not list or len(value) > count:
        raise _invalid()
    items = tuple(_text(item, 400) for item in value)
    if len({item.strip().casefold() for item in items}) != len(items):
        raise _invalid()
    return items


def _program(obj, no_program):
    """Check wire shape only. The independent verifier owns language and behavior checks."""
    if no_program:
        if obj is not None:
            raise _invalid()
        return None
    if type(obj) is not dict or set(obj) != {"field", "rules", "tests"}:
        raise _invalid()
    field, rules, tests = obj["field"], obj["rules"], obj["tests"]
    _text(field, 45, allow_blank=True)
    if field.strip() != field or "<" in field or ">" in field:
        raise _invalid()
    limits = {"minutes": (1, 1440), "capacity": (1, 2048), "maxClicks": (0, 100000)}
    keys = {"allow", "allowPause", "code", "message"} | set(limits)
    if (type(rules) is not dict or not rules or not rules.keys() <= keys
            or type(tests) is not list or not 2 <= len(tests) <= 12):
        raise _invalid()
    for expression in rules.values():
        _text(expression, 512)
    seen = set()
    coverage = dict.fromkeys(rules, 0)
    for test in tests:
        if type(test) is not dict or set(test) != {"url", "value", "signedIn", "expect"}:
            raise _invalid()
        url, value = _text(test["url"], 2048), test["value"]
        signed, expect = test["signedIn"], test["expect"]
        _text(value, 256, allow_blank=True)
        if (not url.lower().startswith("https://") or (value and not field) or type(signed) is not bool
                or type(expect) is not dict or not expect or not expect.keys() <= rules.keys()
                or (url, value, signed) in seen):
            raise _invalid()
        seen.add((url, value, signed))
        for key, result in expect.items():
            coverage[key] += 1
            if key in limits:
                low, high = limits[key]
                if type(result) is not int or not low <= result <= high:
                    raise _invalid()
            elif key == "message":
                _text(result, 160, allow_blank=True)
            elif key == "code":
                if type(result) is not str or result and not re.fullmatch("[a-zA-Z0-9]{8}", result):
                    raise _invalid()
            elif type(result) is not bool:
                raise _invalid()
    if min(coverage.values()) < 2:
        raise _invalid()
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def parse_analysis(raw, request_sha256, *, link_policy=False, feature=False):
    """Parse one text block from a complete provider response, not its envelope.

    The caller supplies the digest of the actual authorized request. This is
    provenance, not proof that the response is correct or independently verified.
    No raw response or accepted text should be exported without separate review.
    """
    if (type(link_policy) is not bool or type(feature) is not bool or link_policy and feature
            or type(raw) is not bytes or not 1 <= len(raw) <= 8192
            or type(request_sha256) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", request_sha256)):
        raise _invalid()
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise _invalid() from None
    fields = {"schema", "engineeringContext", "requirementClarity", "summary",
              "questions", "proposedCriteria"}
    if link_policy:
        fields.update(("minutes", "capacity"))
    if feature:
        fields.add("program")
        # Older schema 3 responses did not include inferred choices.
        if type(obj) is dict and "assumptions" in obj:
            fields.add("assumptions")
    clarity = ("well-defined", "ambiguous", "unsupported") if feature else ("well-defined", "ambiguous")
    if (type(obj) is not dict or set(obj) != fields
            or type(obj["schema"]) is not int or obj["schema"] != (3 if feature else 2 if link_policy else 1)
            or obj["engineeringContext"] not in ("greenfield", "brownfield", "undetermined")
            or obj["requirementClarity"] not in clarity):
        raise _invalid()
    questions = _items(obj["questions"], 6)
    criteria = _items(obj["proposedCriteria"], 12)
    assumptions = _items(obj.get("assumptions", []), 4)
    if obj["requirementClarity"] == "unsupported":
        if questions or criteria:
            raise _invalid()
    elif obj["requirementClarity"] == "ambiguous":
        if not questions:
            raise _invalid()
    elif questions or not criteria:
        raise _invalid()
    for field, maximum in (("minutes", 1440), ("capacity", 2048)):
        value = obj.get(field)
        if value is not None and (type(value) is not int or not 1 <= value <= maximum
                                  or obj["engineeringContext"] != "brownfield" or questions):
            raise _invalid()
    actionable = obj["requirementClarity"] == "well-defined"
    if feature and actionable and obj["engineeringContext"] != "brownfield":
        raise _invalid()
    program = _program(obj["program"], not actionable) if feature else None
    return Analysis(request_sha256, sha256(raw).hexdigest(), obj["engineeringContext"],
                    obj["requirementClarity"], _text(obj["summary"], 800),
                    questions, criteria, obj.get("minutes"), obj.get("capacity"), link_policy, program, assumptions)


@dataclass(frozen=True)
class AnalysisMessage:
    """Validated analysis response; reported usage is not billing evidence."""
    analysis: Analysis
    envelope_sha256: str
    model: str
    reported_input_tokens: int
    reported_output_tokens: int


def _count(value, limit):
    if type(value) is not int or not 1 <= value <= limit:
        raise _invalid()
    return value


def _reject_constant(_):
    raise _invalid()


def parse_message(raw, request, approval):
    """Validate the complete Messages envelope for a trusted admitted request.

    This is not a transport, a dispatch authorization or a receipt. The caller
    must bind the actual sent bytes and response to the same persisted ticket.
    Unknown billed dimensions are refused rather than treated as free. No
    provider text, identifier, usage record or secret is retained on failure.
    Keep financial reservations until authoritative reconciliation.
    """
    if (type(raw) is not bytes or not 1 <= len(raw) <= 131072
            or request.digest() != approval.digest):
        raise _invalid()
    input_limit = _count(approval.input_limit, 8192)
    output_limit = _count(request.max_tokens, 2048)
    try:
        msg = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                         parse_constant=_reject_constant)
        required = {"id", "type", "role", "model", "content", "stop_reason", "usage"}
        nullable = {"stop_sequence", "container", "diagnostics", "stop_details"}
        if (type(msg) is not dict or not required <= set(msg)
                or set(msg) - required - nullable
                or any(msg.get(k) is not None for k in nullable)
                or msg["type"] != "message" or msg["role"] != "assistant"
                or msg["model"] != request.model or msg["stop_reason"] != "end_turn"
                or type(msg["id"]) is not str
                or not re.fullmatch(r"msg_[A-Za-z0-9_-]{1,200}", msg["id"])):
            raise _invalid()
        blocks = msg["content"]
        if type(blocks) is not list or len(blocks) != 1:
            raise _invalid()
        block = blocks[0]
        if (type(block) is not dict or not {"type", "text"} <= set(block)
                or set(block) - {"type", "text", "citations"}
                or block["type"] != "text" or type(block["text"]) is not str
                or block.get("citations") is not None):
            raise _invalid()
        usage = msg["usage"]
        counts = {"input_tokens", "output_tokens"}
        optional_zero = {"cache_creation_input_tokens", "cache_read_input_tokens"}
        standard = {"inference_geo": "global", "service_tier": "standard", "speed": "standard"}
        details = {"cache_creation": {"ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens"},
                   "output_tokens_details": {"thinking_tokens"},
                   "server_tool_use": {"web_search_requests", "web_fetch_requests"}}
        if (type(usage) is not dict or not counts <= set(usage)
                or set(usage) - counts - optional_zero - set(standard) - set(details)
                or any(usage[k] != standard[k] for k in set(standard) & set(usage))
                or any(type(usage[k]) is not int or usage[k] != 0
                       for k in optional_zero & set(usage))):
            raise _invalid()
        for field, keys in details.items():
            values = usage.get(field)
            if values is not None and (type(values) is not dict or set(values) != keys
                                       or any(type(v) is not int or v != 0 for v in values.values())):
                raise _invalid()
        input_tokens = _count(usage["input_tokens"], input_limit)
        output_tokens = _count(usage["output_tokens"], output_limit)
        analysis = parse_analysis(block["text"].encode("utf-8"), request.digest(),
                                  link_policy=request.link_policy, feature=request.feature)
    except (ValueError, RecursionError):
        raise _invalid() from None
    return AnalysisMessage(analysis, sha256(raw).hexdigest(), request.model,
                           input_tokens, output_tokens)
