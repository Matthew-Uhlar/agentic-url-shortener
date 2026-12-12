"""Recognize complete local requests for the supported short-link rules."""
import re

import features


_PAUSE = r"(?:pause and resume|suspend and restore)"
_CREATORS = r"(?:(?:signed[- ]in )?(?:link creators|creators|users))"
_LINKS = r"(?:short |shortened )?links"
_CODES = r"(?:a custom (?:8[- ]character )?(?:short )?code|custom (?:8[- ]character )?(?:short )?codes|their own short codes)"
_SIGNED_IN = r"signed[- ]in users"


def _case(signed_in, value="", **expect):
    return dict(url="https://example.org/guide", value=value, signedIn=signed_in, expect=expect)


def _draft(summary, criteria, rules, tests, field=""):
    program = features.validate(dict(field=field, rules=rules, tests=tests))
    return dict(status="rules", summary=summary, program=program, criteria=criteria)


def _pause():
    return _draft(
        "Let signed-in creators pause and resume their new short links.",
        ["Only the signed-in creator can pause or resume a link.",
         "A paused link sends no redirect and records no click.",
         "Resuming a link preserves its original expiration."],
        {"allowPause": "signedIn"},
        [_case(True, allowPause=True), _case(False, allowPause=False)])


def _clicks(count):
    label = "click" if count == 1 else "clicks"
    return _draft(
        f"Limit each new short link to {count} successful {label}.",
        [f"Each new link allows up to {count} successful GET redirects before reaching its limit.",
         "HEAD requests and test checks do not consume clicks.",
         "After the limit, the link returns 410 without a destination."],
        {"maxClicks": str(count)},
        [_case(True, maxClicks=count), _case(False, maxClicks=count)])


def _custom_code():
    valid = "signedIn and len(value) == 8 and value.isascii() and value.isalnum()"
    anonymous = "Sign in to choose a short code."
    invalid = "Use exactly eight letters (A-Z or a-z) or digits (0-9)."
    return _draft(
        "Let signed-in users choose an optional eight-character code for a new short link.",
        ["Accept exactly eight ASCII letters or digits and preserve their case.",
         "Reject custom codes from signed-out visitors and never replace an existing link.",
         "Leave the code empty to generate one automatically."],
        {"allow": f"not value or ({valid})",
         "message": f"'' if not value or ({valid}) else ({invalid!r} if signedIn else {anonymous!r})",
         "code": f"value if {valid} else ''"},
        [_case(True, "Guide123", allow=True, message="", code="Guide123"),
         _case(False, "Guide123", allow=False, message=anonymous, code=""),
         _case(True, "bad-code", allow=False, message=invalid, code=""),
         _case(False, allow=True, message="", code=""),
         _case(True, allow=True, message="", code="")],
        field="Custom code (optional)")


def preview(requirement):
    """Return one complete rule program, or None when any part is unrecognized."""
    if type(requirement) is not str or not 1 <= len(requirement) <= 4000 or not requirement.isascii():
        return None
    text = " ".join(requirement.lower().split()).removesuffix(".")
    if (re.fullmatch(rf"(?:let {_CREATORS}|allow {_CREATORS} to) {_PAUSE} their (?:own )?{_LINKS}", text)
            or re.fullmatch(rf"(?:(?:let me|allow me to) )?{_PAUSE} my (?:own )?{_LINKS}", text)
            or re.fullmatch(rf"(?:let creators|allow creators to) {_PAUSE} {_LINKS} they created", text)):
        return _pause()
    limit = re.fullmatch(r"limit (?:each|every) (?:new )?(?:short |shortened )?link to ([1-9][0-9]{0,5}) clicks?", text)
    if not limit:
        limit = re.fullmatch(r"set a (?:limit|maximum) of ([1-9][0-9]{0,5}) clicks? per (?:short )?link", text)
    if limit and int(limit[1]) <= 100_000:
        return _clicks(int(limit[1]))
    if (re.fullmatch(rf"(?:let {_SIGNED_IN}|allow {_SIGNED_IN} to) (?:choose|pick|set) {_CODES}", text)
            or re.fullmatch(rf"(?:allow|enable) custom (?:8[- ]character )?(?:short )?codes for {_SIGNED_IN}", text)):
        return _custom_code()
    return None
