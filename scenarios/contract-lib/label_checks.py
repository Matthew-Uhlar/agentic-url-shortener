"""Independent acceptance checks for creation-time public labels."""
import uuid

import checks
from checks import body_json, check, expect, expect_problem, expect_status


def _url():
    return "https://example.org/labels/" + uuid.uuid4().hex


def _assert_label(data, expected):
    expect(isinstance(data, dict), "expected a link object")
    if expected is None:
        expect("label" not in data, "unlabeled link must omit the label field")
    else:
        expect(data.get("label") == expected, "label differs from the stripped input")


def _read(ctx, code, url, label):
    response = ctx.client.get("/api/links/" + code)
    expect_status(response, 200, "read link metadata")
    data = body_json(response, "metadata")
    _assert_label(data, label)
    expect(data.get("code") == code and data.get("url") == url, "link identity or destination changed")
    redirect = checks._expect_redirect(ctx, code, url)
    expect(not any("label" in key.lower() for key in redirect.headers), "label header on redirect")
    if label:
        wire = "\n".join(redirect.headers.values()).encode() + b"\n" + redirect.body
        expect(label.encode() not in wire, "redirect disclosed a label")


def _create(ctx, raw, expected):
    url = _url()
    _, data = ctx.create_ok(url, "create link with label", label=raw)
    _assert_label(data, expected)
    expect(data.get("url") == url, "label changed the destination")
    _read(ctx, data["code"], url, expected)
    return data["code"], url, expected


@check("s5.label_roundtrip", 5)
def _roundtrip(ctx):
    # Also used in post-promotion smoke. No database access or baseline seeds needed.
    marker = "review-" + uuid.uuid4().hex
    first = _create(ctx, "\u2003  " + marker + "  \u3000", marker)
    second = _create(ctx, marker, marker)
    expect(first[0] != second[0], "duplicate labels must not merge links")
    _read(ctx, *first)
    ctx.state["labeled"] = [first, second]


@check("s5.label_boundaries", 5)
def _boundaries(ctx):
    # A supplementary character occupies two Java char positions but one code point.
    maximum = "\U0001f680" * 40
    for value in ("\U0001f680", maximum, "Café  \u6771\u4eac e\u0301"):
        item = _create(ctx, "  " + value + "\u2003", value)
        ctx.state.setdefault("label_boundaries", []).append(item)


@check("s5.invalid_labels", 5, "db")
def _invalid(ctx):
    db = ctx.need_db()
    db.grant_checker()
    prefix = _url() + "/"
    bad = [None, True, 42, 1.25, [], {}, "", "   ", "\u2003\u3000", "a" * 41,
           "\U0001f680" * 41, "\tstart", "end\n", "mid\x00dle", "a\x7fb", "a\x85b", "a\x9fb"]
    for index, label in enumerate(bad):
        response = ctx.create(prefix + str(index), label=label)
        expect_problem(response, 400, what=f"invalid label case {index}")
    count = db.json("""SELECT to_json(count(*)) FROM public.links
                       WHERE starts_with(url, :'prefix')""", variables={"prefix": prefix})
    expect(count == 0, "invalid label submissions created links")


@check("s5.unlabeled_compatibility", 5)
def _unlabeled(ctx):
    seeds = ctx.state.get("seeds")
    expect(seeds is not None, "missing pre-migration links")
    url = _url()
    _, data = ctx.create_ok(url, "create without label")
    _assert_label(data, None)
    rows = [(item["code"], item["url"], None) for item in (seeds["seed"], seeds["legacy"], data)]
    for row in rows:
        _read(ctx, *row)
    ctx.state["unlabeled"] = rows


def _restart(ctx):
    for name, count in (("labeled", 2), ("label_boundaries", 3), ("unlabeled", 3)):
        rows = ctx.state.get(name, [])
        expect(len(rows) == count, "label cases incomplete before restart")
        for row in rows:
            _read(ctx, *row)


def register_restart():
    original = checks.restart_checks

    def with_labels(stages):
        return [("s5.labels_survive_restart", 5, _restart), *original(stages)]

    checks.restart_checks = with_labels
