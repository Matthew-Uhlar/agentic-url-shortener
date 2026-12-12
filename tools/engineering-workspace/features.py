"""Pure, bounded URL rules. Model text is parsed as data and never run as Python.

Only the trusted application may enforce these results. The normal destination,
identity, redirect and authorization checks still apply to every link.
"""
import ast
import operator
import unicodedata
from urllib.parse import urlsplit


_MAX_INT = 1_000_000_000
_MAX_TEXT = 2048
_CONTEXT = dict(url=str, host=str, path=str, query=str, value=str, signedIn=bool,
                minutes=int, capacity=int)
_RULES = dict(allow=bool, message=str, minutes=int, capacity=int, maxClicks=int,
              allowPause=bool, code=str)
_LIMITS = dict(minutes=(1, 1440), capacity=(1, 2048), maxClicks=(0, 100_000))


def _require(ok):
    if not ok:
        raise ValueError("Invalid or unsupported URL rule.")


def _text(value, maximum):
    _require(type(value) is str and len(value) <= maximum
             and all(not unicodedata.category(c).startswith("C") for c in value))
    return value


def _bounded(value):
    if type(value) is int:
        _require(abs(value) <= _MAX_INT)
    elif type(value) is str:
        _require(len(value) <= _MAX_TEXT)
    else:
        _require(type(value) is bool)
    return value


def _result(key, value):
    _require(type(value) is _RULES[key])
    if key in _LIMITS:
        low, high = _LIMITS[key]
        _require(low <= value <= high)
    elif key == "message":
        _text(value, 160)
    elif key == "code":
        _require(not value or len(value) == 8 and value.isascii() and value.isalnum())
    return value


def _multiply(left, right):
    if type(left) is str or type(right) is str:
        text, n = (left, right) if type(left) is str else (right, left)
        _require(abs(n) <= _MAX_TEXT and len(text) * n <= _MAX_TEXT)
    else:
        _require(not left or abs(right) <= _MAX_INT // abs(left))
    return left * right


def _replace(text, old, new, count=-1):
    matches = text.count(old)
    if count >= 0:
        matches = min(matches, count)
    _require(len(text) + matches * (len(new) - len(old)) <= _MAX_TEXT)
    return text.replace(old, new, count)


def _integer(text):
    digits = text[1:] if text.startswith(("+", "-")) else text
    _require(len(digits) <= 10 and digits.isascii() and digits.isdecimal())
    return int(text)


# Each entry selects a fixed, unbound primitive operation. Never look up an
# attribute on an input value or resolve a name from the interpreter environment.
_METHODS = {
    "lower": (str.lower, str, ()), "upper": (str.upper, str, ()),
    "casefold": (str.casefold, str, ()), "title": (str.title, str, ()),
    "capitalize": (str.capitalize, str, ()), "isdigit": (str.isdigit, bool, ()),
    "isdecimal": (str.isdecimal, bool, ()), "isalpha": (str.isalpha, bool, ()),
    "isalnum": (str.isalnum, bool, ()), "isascii": (str.isascii, bool, ()),
    "islower": (str.islower, bool, ()), "isupper": (str.isupper, bool, ()),
    "isspace": (str.isspace, bool, ()), "strip": (str.strip, str, (), (str,)),
    "lstrip": (str.lstrip, str, (), (str,)), "rstrip": (str.rstrip, str, (), (str,)),
    "startswith": (str.startswith, bool, (str,)), "endswith": (str.endswith, bool, (str,)),
    "count": (str.count, int, (str,)), "find": (str.find, int, (str,)),
    "rfind": (str.rfind, int, (str,)), "removeprefix": (str.removeprefix, str, (str,)),
    "removesuffix": (str.removesuffix, str, (str,)),
    "replace": (_replace, str, (str, str), (str, str, int)),
}
_FUNCTIONS = {
    "len": (len, int, (str,)), "int": (_integer, int, (str,)),
    "str": (str, str, (str,), (int,), (bool,)), "abs": (abs, int, (int,)),
    "min": (min, int, (int, int)), "max": (max, int, (int, int)),
    "startswith": (str.startswith, bool, (str, str)),
    "endswith": (str.endswith, bool, (str, str)),
}
_ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: _multiply,
               ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_COMPARE = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
            ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
            ast.In: lambda x, y: x in y, ast.NotIn: lambda x, y: x not in y}


def _node(node, depth=1):
    """Check all branches and return a primitive type and a trusted evaluator."""
    _require(depth <= 16)

    def child(part):
        return _node(part, depth + 1)

    if isinstance(node, ast.Constant):
        value = _bounded(node.value)
        if type(value) is str:
            _text(value, _MAX_TEXT)
        return type(value), lambda env: value
    if isinstance(node, ast.Name):
        _require(node.id in _CONTEXT)
        return _CONTEXT[node.id], lambda env: env[node.id]
    if isinstance(node, ast.Call):
        _require(not node.keywords)
        if isinstance(node.func, ast.Attribute):
            _require(node.func.attr in _METHODS)
            kind, target = child(node.func.value)
            _require(kind is str)
            fn, result, *signatures = _METHODS[node.func.attr]
            args = [target]
        else:
            _require(isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS)
            fn, result, *signatures = _FUNCTIONS[node.func.id]
            args = []
        parameters = [child(arg) for arg in node.args]
        _require(tuple(t for t, _ in parameters) in signatures)
        args.extend(arg for _, arg in parameters)
        return result, lambda env: _bounded(fn(*(arg(env) for arg in args)))
    if isinstance(node, ast.Subscript):
        kind, target = child(node.value)
        _require(kind is str)
        if isinstance(node.slice, ast.Slice):
            indices = []
            for part in (node.slice.lower, node.slice.upper, node.slice.step):
                if part is None:
                    indices.append(lambda env: None)
                else:
                    t, index = child(part)
                    _require(t is int)
                    indices.append(index)
            return str, lambda env: target(env)[slice(*(i(env) for i in indices))]
        t, index = child(node.slice)
        _require(t is int)
        return str, lambda env: target(env)[index(env)]
    if isinstance(node, ast.UnaryOp):
        kind, operand = child(node.operand)
        if isinstance(node.op, ast.Not):
            return bool, lambda env: not operand(env)
        _require(kind is int and type(node.op) in (ast.UAdd, ast.USub))
        return int, operand if isinstance(node.op, ast.UAdd) else lambda env: -operand(env)
    if isinstance(node, ast.BinOp):
        op = type(node.op)
        left, x = child(node.left)
        right, y = child(node.right)
        _require(op in _ARITHMETIC)
        if op is ast.Add and left is right is str:
            def concatenate(env):
                a, b = x(env), y(env)
                _require(len(a) + len(b) <= _MAX_TEXT)
                return a + b
            return str, concatenate
        if op is ast.Mult and {left, right} == {str, int}:
            return str, lambda env: _multiply(x(env), y(env))
        _require(left is right is int)
        return int, lambda env: _bounded(_ARITHMETIC[op](x(env), y(env)))
    if isinstance(node, ast.Compare):
        parts = [child(part) for part in (node.left, *node.comparators)]
        operations = [type(op) for op in node.ops]
        for i, op in enumerate(operations):
            kind = parts[i][0]
            _require(op in _COMPARE and kind is parts[i+1][0])
            if op in (ast.In, ast.NotIn):
                _require(kind is str)

        def compare(env):
            previous = parts[0][1](env)
            for op, (_, part) in zip(operations, parts[1:]):
                current = part(env)
                if not _COMPARE[op](previous, current):
                    return False
                previous = current
            return True
        return bool, compare
    if isinstance(node, ast.BoolOp):
        parts = [child(part) for part in node.values]
        _require(all(t is parts[0][0] for t, _ in parts))
        stop = isinstance(node.op, ast.Or)

        def boolean(env):
            for _, part in parts:
                value = part(env)
                if bool(value) == stop:
                    return value
            return value
        return parts[0][0], boolean
    if isinstance(node, ast.IfExp):
        _, test = child(node.test)
        kind, yes = child(node.body)
        other, no = child(node.orelse)
        _require(kind is other)
        return kind, lambda env: yes(env) if test(env) else no(env)
    raise ValueError("Unsupported URL rule expression.")


def _rule(key, source):
    # Bound input before parsing. No compilation, imports, captures or object lookup.
    _require(_text(source, 512).strip())
    try:
        tree = ast.parse(source.strip(), mode="eval")
        _require(sum(1 for _ in ast.walk(tree)) <= 96)
        result, evaluate_node = _node(tree.body)
        _require(result is _RULES[key])
        if isinstance(tree.body, ast.Constant):
            _result(key, tree.body.value)
        return evaluate_node
    except (SyntaxError, RecursionError, ValueError, OverflowError):
        raise ValueError("Invalid URL rule expression.") from None


def _keys(obj, allowed, *, exact=False):
    _require(type(obj) is dict and 0 < len(obj) <= len(allowed))
    _require(all(type(k) is str and k in allowed for k in obj))
    if exact:
        _require(len(obj) == len(allowed))


def _context(url, value, signed_in, minutes, capacity, field):
    _text(url, 2048)
    _text(value, 256)
    _require(type(signed_in) is bool and (field or not value))
    _result("minutes", minutes)
    _result("capacity", capacity)
    _require(not any(c.isspace() for c in url) and "\\" not in url)
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        _require(parsed.scheme == "https" and host and host.isascii() and len(host) <= 253)
        _require(parsed.netloc.lower() in (host, host + ":443"))
        for label in host.split("."):
            _require(0 < len(label) <= 63 and label[0] != "-" and label[-1] != "-"
                     and label.replace("-", "").isalnum())
        _require("." in host and host.split(".")[-1][0].isalpha())
    except ValueError:
        raise ValueError("Invalid URL rule input.") from None
    return dict(url=url, host=host, path=parsed.path, query=parsed.query, value=value,
                signedIn=signed_in, minutes=minutes, capacity=capacity)


def _prepare(program):
    _keys(program, {"field", "rules", "tests"}, exact=True)
    field = _text(program["field"], 45)
    _require(field == field.strip() and "<" not in field and ">" not in field)
    rules, tests = program["rules"], program["tests"]
    _keys(rules, _RULES)
    _require(type(tests) is list and 2 <= len(tests) <= 12)
    functions = {key: _rule(key, source) for key, source in rules.items()}
    cases, seen = [], set()
    for case in tests:
        _keys(case, {"url", "value", "signedIn", "expect"}, exact=True)
        _context(case["url"], case["value"], case["signedIn"], 60, 1024, field)
        identity = case["url"], case["value"], case["signedIn"]
        _require(identity not in seen)
        seen.add(identity)
        _keys(case["expect"], rules)
        expected = {k: _result(k, v) for k, v in case["expect"].items()}
        cases.append(dict(case, expect=expected))
    _require(all(sum(k in case["expect"] for case in cases) >= 2 for k in rules))
    return dict(field=field, rules=dict(rules), tests=cases), functions


def validate(program):
    """Validate syntax, return types, coverage and test shapes. No user data is run."""
    return _prepare(program)[0]


def _defaults(minutes, capacity):
    return dict(allow=True, message="", minutes=_result("minutes", minutes),
                capacity=_result("capacity", capacity), maxClicks=0, allowPause=False, code="")


def _apply(functions, env):
    result = _defaults(env["minutes"], env["capacity"])
    try:
        for key, rule in functions.items():
            result[key] = _result(key, rule(env))
    except (ArithmeticError, IndexError, ValueError):
        # A malformed or out-of-bounds result cannot partially update a link.
        raise ValueError("URL rule failed a runtime check.") from None
    if not env["signedIn"] and (result["allowPause"] or result["code"]):
        raise ValueError("Creator controls require a signed-in user.")
    return result


def depends_on_defaults(program):
    """A standalone settings patch cannot safely compose with these rules."""
    if not program:
        return False
    defaults = {"minutes", "capacity"}
    return bool(defaults.intersection(program["rules"])) or any(
        isinstance(node, ast.Name) and node.id in defaults
        for expression in program["rules"].values()
        for node in ast.walk(ast.parse(expression.strip(), mode="eval")))


def evaluate(program, url, value, signed_in, minutes, capacity):
    """Return all seven typed outputs. On refusal the caller must not create a link."""
    checked, functions = _prepare(program)
    env = _context(url, value, signed_in, minutes, capacity, checked["field"])
    return _apply(functions, env)


def same_rules(program, active):
    """Changing the examples alone cannot change how links are created."""
    return active is not None and all(program[k] == active[k] for k in ("field", "rules"))


def run_tests(program, minutes, capacity, active=None):
    """Report model-supplied cases and distinct, application-owned guardrails."""
    checked, functions = _prepare(program)
    defaults = _defaults(minutes, capacity)
    reports = []
    changed = False
    safe = True
    for index, case in enumerate(checked["tests"], 1):
        env = _context(case["url"], case["value"], case["signedIn"], minutes, capacity, checked["field"])
        expected = case["expect"]
        try:
            output = _apply(functions, env)
            actual = {k: output[k] for k in expected}
        except ValueError:
            actual = {}
            safe = False
        passed = actual == expected
        if active is None:
            changed |= passed and any(actual[k] != defaults[k] for k in expected)
        reports.append(dict(name=f"Generated case {index}", passed=passed, expected=expected, actual=actual))

    if active is not None:
        prior, previous = _prepare(active)
        # A replacement may omit the very path or output that used to change.
        # Replay both sets of inputs, never the previous expected answers.
        for case in checked["tests"] + prior["tests"]:
            def observe(document, rules):
                value = case["value"] if document["field"] else ""
                env = _context(case["url"], value, case["signedIn"], minutes, capacity, document["field"])
                return _apply(rules, env)

            try:
                proposed = observe(checked, functions)
            except ValueError:
                safe = False
                continue
            try:
                changed |= proposed != observe(prior, previous)
            except ValueError:
                # A prior rule that cannot evaluate a new input is not proof of a change.
                continue

    # Probe both identities without depending on any generated expected answer.
    for signed_in in (False, True):
        env = _context("https://example.org/", "", signed_in, minutes, capacity, checked["field"])
        try:
            output = _apply(functions, env)
            safe &= all(type(output[k]) is t and (k in functions or output[k] == defaults[k])
                        for k, t in _RULES.items())
        except ValueError:
            safe = False
    for name, passed in (("Runtime bounds and unchanged defaults", safe),
                         ("Observable change from active rules" if active is not None else
                          "Observable change from current settings", changed)):
        reports.append(dict(name=name, passed=passed, expected={"ok": True}, actual={"ok": passed}))
    return reports
