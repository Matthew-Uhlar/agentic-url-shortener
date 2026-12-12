"""Parent-owned expectations for demo.ShortCode.isValid(String).

Run this module in the coordinator. The child receives inputs and fresh correlation
tokens. Tokens correlate a response with this batch. They do not attest to which
code inside the child produced it.
"""

from base64 import b64encode
from dataclasses import dataclass
import re
import secrets
import string


MAX_STDOUT = 128 * 1024
MAX_STDERR = 8 * 1024
MAX_REQUEST = 96 * 1024
_ASCII_CODE = re.compile(r"[A-Za-z0-9]{8}")


@dataclass(frozen=True)
class Case:
    token: bytes
    answer: bool


def build_batch() -> tuple[bytes, tuple[Case, ...]]:
    """Build this run's request and retain the expected results in the parent."""
    values = [
        None, "", "       x", "1234567", "123456789", "abc.defg", "abc/defg",
        "abc\tdefg", "abc\ndefg", "é2345678", "１２３４５６７８", "A" * 4096,
        "00000000", "ZZZZZZZZ", "aZ0mN9x1", "abcdefgh",
    ]
    for index in range(8):
        for codepoint in range(128):
            template = "Az123456"
            values.append(template[:index] + chr(codepoint) + template[index + 1:])

    alphabet = string.ascii_letters + string.digits
    for _ in range(16):
        valid = "".join(secrets.choice(alphabet) for _ in range(8))
        index = secrets.randbelow(8)
        invalid = valid[:index] + secrets.choice("_.-💡") + valid[index + 1:]
        values.extend((valid, invalid))

    secrets.SystemRandom().shuffle(values)
    request = bytearray()
    cases = []
    for value in values:
        token = secrets.token_hex(16).encode("ascii")
        encoded = b"-" if value is None else b64encode(value.encode("utf-8"))
        request.extend(token + b"\t" + encoded + b"\n")
        cases.append(Case(token, value is not None and _ASCII_CODE.fullmatch(value) is not None))
    if len(request) > MAX_REQUEST:
        raise ValueError("contract request exceeds its byte limit")
    return bytes(request), tuple(cases)


def check_reply(
    expected: tuple[Case, ...], stdout: bytes, stderr: bytes, returncode: int
) -> tuple[bool, str]:
    """Check a completed and independently bounded child execution."""
    if len(stdout) > MAX_STDOUT or len(stderr) > MAX_STDERR:
        return False, "contract output exceeds its byte limit"
    if returncode != 0:
        return False, "candidate process exited unsuccessfully"
    if stderr:
        return False, "candidate process wrote unexpected diagnostic output"
    if not expected or not stdout.endswith(b"\n"):
        return False, "incomplete contract response"
    records = stdout[:-1].split(b"\n")
    if len(records) != len(expected):
        return False, "incorrect number of contract responses"
    for index, (record, case) in enumerate(zip(records, expected), start=1):
        token, separator, answer = record.partition(b"\t")
        if token != case.token or not separator or answer not in (b"true", b"false"):
            return False, f"malformed or miscorrelated response at case {index}"
        if (answer == b"true") != case.answer:
            return False, f"incorrect result at case {index}"
    return True, f"matched {len(expected)} parent-owned expectations"
