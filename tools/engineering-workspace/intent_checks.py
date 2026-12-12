"""Application-owned acceptance examples. No model text supplies an expected result."""
from contextlib import closing
from datetime import datetime
import json
import re
import subprocess
import time
from urllib.parse import unquote, urlsplit

import candidate
import features


_CREATOR = "00000000-0000-4000-8000-000000000001"
_LIMIT = 16  # Bound the number of redirects and storage admissions per example.
_FLAGS = re.ASCII | re.IGNORECASE
_POLITE = re.compile(r"^(?:please,? +)?(?:(?:can|could|would) you +)?(?:please,? +)?", _FLAGS)
_BOUNDARY = re.compile(r"""'[^'\r\n]*'|"[^"\r\n]*"|[.!?](?=\s)|[\r\n]""")
# Only fix spelling in specific grammar positions. Never spellcheck a path,
# quoted text, a number, or a word that might change the scope of the rule.
_WORDS = {word: i for i, word in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split(), 1)}
_COUNT = r"(?P<count>[1-9][0-9]{0,5}|" + "|".join(_WORDS) + ")"
_DURATION = _COUNT + r" ?(?P<unit>mins?|minutes?|mintues?|minuts?|minites?|hrs?|hours?)"
_LINKS = r"(?:(?:all|each|every) )?(?:new )?(?:short(?:ened)? )?(?:links?|urls?)"
_EXPIRE = r"(?:expire|exprie|exipre|expier)s?"
_LIFETIME = rf"(?:to |should |must )?(?:{_EXPIRE} (?:after|in)|lasts?(?: for)?|be valid for)"
_SCOPE = (
    r"(?:(?:(?:whose |with (?:a |the )?)(?:destination )?paths? |(?:that |which )?)"
    r"(?:(?:starts?|starting|begins?|beginning|strats) with |prefix )|under )"
    r"""(?P<mark>['"\x60]?)(?P<path>/?[a-z0-9_-]{1,32}/)(?P=mark)""")
_TAIL = (
    r"(?:,? (?:and )?show (?:the creator )?(?:the )?message (?P<quote>['\"])(?P<message>[^'\"\r\n]{1,80})(?P=quote))?"
    r"(?:,? (?:(?:and|but) )?(?:leave|keep) (?:all )?(?:other links|everything else|/catalog/?(?: links)?) "
    r"(?:unchanged|the same|as is))?")
_PREFIX = re.compile(
    rf"(?:(?P<verb>{_EXPIRE}) |(?:set |make |have )?){_LINKS} {_SCOPE} "
    rf"(?(verb)(?:after|in)|{_LIFETIME}) {_DURATION}{_TAIL}", _FLAGS)
_DEFAULT = re.compile(
    rf"(?:(?:set |make |have )?{_LINKS} {_LIFETIME}|{_EXPIRE} {_LINKS} (?:after|in)|"
    rf"(?:(?:set|change) (?:the )?)?(?:default )?(?:(?:shortened url|short link|link) )?"
    rf"(?:lifetime|ttl|expiration|expiry)(?: to| of)?) {_DURATION}", _FLAGS)
_STORAGE = re.compile(
    rf"(?:(?:only )?store(?: up to)?|(?:cap|limit) storage (?:at|to)|"
    rf"(?:(?:set|change) (?:the )?)?(?:link |storage )?capacity(?: to| of)?) {_COUNT} links?", _FLAGS)
_CLICKS = _COUNT + r" (?:successful )?clicks?"
_PER_LINK = re.compile(
    rf"(?:(?:limit|cap) (?:each|every) (?:new )?(?:short )?link (?:to|at)|"
    rf"{_LINKS} (?:should |must )?{_EXPIRE} after) {_CLICKS}", _FLAGS)
_CLICK_LIMIT = re.compile(
    rf"(?:set a (?:limit|maximum) of |allow (?:only |up to )?)?{_CLICKS} per (?:short )?link", _FLAGS)
_UI = re.compile(
    r"(?:then )?(?:(?:click|press|choose|select) (?:generate (?:&|and) test|apply to shortener)(?: once)?"
    r"|wait for review before applying|leave it active for verification)", _FLAGS)


def _count(match):
    raw = match["count"].lower()
    return int(raw) if raw.isdigit() else _WORDS[raw]


def _minutes(match):
    return _count(match) * (60 if match["unit"].lower().startswith("h") else 1)


def _defaults(text):
    changes = {}
    for part in re.split(" and ", text, flags=_FLAGS):
        lifetime, storage = _DEFAULT.fullmatch(part), _STORAGE.fullmatch(part)
        if lifetime and "minutes" not in changes and _minutes(lifetime) <= 1440:
            changes["minutes"] = _minutes(lifetime)
        elif storage and "capacity" not in changes and _count(storage) <= 2048:
            changes["capacity"] = _count(storage)
        else:
            return {}
    return changes


def _parse(text):
    if not 0 < len(text) <= 4000:
        return None, {}
    # Preserve quoted message text exactly, including repeated spaces.
    text = re.sub(r"""'[^'\r\n]*'|"[^"\r\n]*"|[ \t]+""",
                  lambda m: m[0] if m[0][0] in "'\"" else " ", text.strip())
    text = _POLITE.sub("", text, count=1).rstrip(".!?").rstrip()
    if not text:
        return None, {}
    match = _PREFIX.fullmatch(text)
    if match:
        minutes = _minutes(match)
        if minutes <= 1440:
            updates = dict(minutes=minutes)
            if match["message"]:
                updates["message"] = match["message"]
            return "/" + match["path"].lstrip("/"), updates
    limit = _PER_LINK.fullmatch(text) or _CLICK_LIMIT.fullmatch(text)
    if limit and _count(limit) <= 100_000:
        return None, dict(maxClicks=_count(limit))
    return None, _defaults(text)


def _sentences(text):
    # Never turn a phrase inside a quoted creator message into an instruction.
    start = 0
    for match in _BOUNDARY.finditer(text):
        if match[0][0] not in ("'", '"'):
            yield text[start:match.start()]
            start = match.end()
    yield text[start:]


def _constraints(requirement, answers):
    prefix, changes = _parse(requirement)
    if changes and not answers:
        return prefix, changes, True
    if not answers:
        sentences = [s.strip() for s in _sentences(requirement) if s.strip()]
        product = [s for s in sentences
                   if not _UI.fullmatch(_POLITE.sub("", s.replace("**", "").rstrip(".!?")))]
        if len(product) == 1 and len(sentences) > 1:
            prefix, changes = _parse(product[0])
            if changes:
                return prefix, changes, True
    # Only a whole match can certify coverage. Preserve independently testable
    # sentences across follow-up details without treating a reply as a rewrite.
    for part in (requirement, *answers):
        for sentence in _sentences(part):
            scope, parsed = _parse(sentence)
            if parsed and not changes:
                prefix, changes = scope, parsed
            elif scope == prefix:
                for key, value in parsed.items():
                    changes.setdefault(key, value)
    return prefix, changes, False


def interpret(text, answers=()):
    """Give the provider a plain-language restatement only for a complete match."""
    prefix, changes, complete = _constraints(text, answers)
    if not complete:
        return None
    if prefix:
        result = f"Set new links whose path starts with {prefix} to expire after {changes['minutes']} minutes"
        if "message" in changes:
            result += f', show the creator the message "{changes["message"]}",'
        return result + " and leave other links unchanged."
    if "maxClicks" in changes:
        return f"Limit each link to {changes['maxClicks']} clicks."
    parts = []
    if "minutes" in changes:
        parts.append(f"Set link lifetime to {changes['minutes']} minutes")
    if "capacity" in changes:
        parts.append(f"Limit storage to {changes['capacity']} links")
    return parts[0] + "".join(" and " + part.lower() for part in parts[1:]) + "."


def _unchanged(program, changes):
    # Extra fields and changes outside the request need review even if a few
    # sampled links happen to behave correctly.
    program = program or {}
    return candidate._binding([program.get("field", ""),
                               {k: v for k, v in program.get("rules", {}).items() if k not in changes}])


def _message(text):
    # Retain a stable comparison even for long, heavily escaped rule output.
    return text if len(json.dumps(text)) <= 320 else "SHA-256 " + candidate._binding(text)


def derive(requirement, state, answers=()):
    """Freeze a small, JSON-safe contract from the submitted text and current policy."""
    prefix, changes, complete = _constraints(requirement, answers)
    policy = {key: state[key] for key in ("minutes", "capacity")}
    prior = state.get("program")
    paths = ["/sale/boots" if "/sale/" in requirement else "/guide", "/catalog"]
    if prefix:
        paths = [prefix + "new-item?size=m", prefix + "boots", prefix, "/catalog" + prefix + "item",
                 prefix[:-1] + "s/?next=" + prefix, "/catalog"]
        # The negative controls cannot establish that every branch of an
        # earlier expression (for example /vip/) survives a scoped override.
        if prior and changes.keys() & prior["rules"].keys():
            complete = False
    cases = []
    for index, path in enumerate(paths):
        signed = index % 2 == 1
        url = ("https://example.com" if signed else "https://example.org") + path
        expected = dict(safe=True)
        if changes:
            base = dict(**policy, allow=True, message="", maxClicks=0, allowPause=False, code="")
            if prior:
                try:
                    base = features.evaluate(prior, url, "", signed, **policy)
                except ValueError:
                    complete = False
                    base = None
            if base and base["allow"]:
                if not prefix or path.startswith(prefix):
                    base.update(changes)
                expected.update({k: base[k] for k in ("minutes", "capacity", "maxClicks", "allowPause")})
                clicks = base["maxClicks"]
                expected.update(status=201, message=_message(base["message"]),
                                headThenGets=[302] * (clicks + 1) + [410] if 0 < clicks <= _LIMIT else [302, 302])
                complete &= clicks <= _LIMIT
            elif base:
                expected.update(status=422)
                complete = False
            else:
                complete = False
        cases.append(dict(url=url, signedIn=signed, expected=expected))
    capacity = changes.get("capacity")
    if capacity and capacity > _LIMIT:
        complete = False
    return dict(policy=policy, cases=cases, capacity=capacity, complete=complete,
                changes=sorted(changes), preserved=_unchanged(prior, changes))


def _check(name, expected, actual):
    return dict(name=name, expected=expected, actual=actual,
                passed=all(actual.get(k) == v for k, v in expected.items()))


class _Admission:
    """Record the actual policy passed to Java, including anonymous link options."""
    def __init__(self, product):
        self.product = product
        self.options = {}

    def call(self, operation, *args):
        if operation == "create":
            self.options = dict(capacity=args[4], maxClicks=args[5], allowPause=args[6] == "true")
        return self.product.call(operation, *args)


def _create(server, product, state, url, signed):
    try:
        return server.create_link(product, state, url, urlsplit(url).hostname, _CREATOR if signed else "")
    except server.HttpError as error:
        if error.status not in (403, 409, 422):
            raise
        return dict(status=error.status)


def _probe(server, product, state, case):
    url, signed, wanted = case["url"], case["signedIn"], case["expected"]
    label = ("Signed-in" if signed else "Guest") + " · " + url
    admission = _Admission(product)
    start = time.time()
    made = _create(server, admission, state, url, signed)
    end = time.time()
    expected = dict(wanted)
    actual = dict(status=made["status"])
    if made["status"] != 201:
        actual["safe"] = made["status"] in (403, 409, 422)
        return _check(label, expected, actual)
    headers = made["headers"]
    expiry = datetime.fromisoformat(headers["Link-Expires-At"]).timestamp()
    minutes = round((expiry - start) / 60)
    accurate = 1 <= minutes <= 1440 and start - .1 <= expiry - 60 * minutes <= end + .1
    code = headers["Location"].removeprefix("/s/")
    actual.update(minutes=minutes, message=_message(unquote(headers.get("Link-Message", ""))),
                  **admission.options)
    if signed:
        links = json.loads(product.call("mine", _CREATOR)["body"])["links"]
        item = next(row for row in links if row["code"] == code)
        actual.update(maxClicks=item["maxClicks"], allowPause=item["allowPause"])
    expected.setdefault("headThenGets", [302, 302])
    methods = ["HEAD"] + ["GET"] * (len(expected["headThenGets"]) - 1)
    results = [product.call("resolve", code, method) for method in methods]
    destinations = all(row["headers"].get("Location") == (url if row["status"] == 302 else None)
                       for row in results)
    actual.update(safe=accurate and destinations and made["body"] == url,
                  headThenGets=[row["status"] for row in results])
    return _check(label, expected, actual)


def verify(root, plan, intent):
    """Only the trusted adapter and disposable, private-pipe Java worker run here."""
    import server  # Avoid a cycle with the server's reviewer entry point.

    checks = []
    try:
        program = features.validate(plan["program"])
        if plan["policy"] != intent["policy"]:
            raise ValueError("Policy changed")
        state = dict(intent["policy"], program=program)
        complete = intent["complete"] and intent["preserved"] == _unchanged(program, intent["changes"])
        with closing(server.Product(root, "127.0.0.1:1")) as product:
            unsafe = _create(server, product, state, "http://example.org/guide", False)
            checks.append(_check("Reject insecure destination", dict(status=422), dict(status=unsafe["status"])))
            admitted = 0
            for case in intent["cases"]:
                if admitted >= case["expected"].get("capacity", state["capacity"]):
                    complete = False
                    break
                row = _probe(server, product, state, case)
                checks.append(row)
                admitted += row["actual"]["status"] == 201
            capacity = intent["capacity"]
            if capacity and capacity <= _LIMIT:
                results = [_create(server, product, state, "https://example.org/storage", False)["status"]
                           for _ in range(capacity - admitted + 1)]
                checks.append(_check("Storage limit and first excess link",
                                     dict(statuses=[201] * (capacity - admitted) + [503]), dict(statuses=results)))
    except (OSError, subprocess.SubprocessError, server.HttpError, server.Denied, ValueError,
            TypeError, KeyError, StopIteration, RecursionError):
        return dict(status="unavailable", checks=checks, reason="Could not complete isolated product checks.")
    if not all(row["passed"] for row in checks):
        return dict(status="failed", checks=checks, reason="The product contradicted an independent check.")
    if not complete:
        return dict(status="confirmation", checks=checks,
                    reason="These examples do not establish the full request. Review the proposed behavior.")
    return dict(status="verified", checks=checks, reason="Independent product examples passed.")
