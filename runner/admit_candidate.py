"""Admission of a single greenfield-short-code-v1 text addition."""

import hashlib
import json
import os
import re
import stat
import sys


SOURCE_PATH = b"src/main/java/demo/ShortCode.java"
FIXTURE = "greenfield-short-code-v1"
MAX_PROPOSAL_BYTES = 256 * 1024
MAX_DIFF_BYTES = 128 * 1024
MAX_SOURCE_BYTES = 64 * 1024


class ProposalError(ValueError):
    """The proposal could not be read or did not pass admission."""


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ProposalError("Duplicate proposal field")
        fields[key] = value
    return fields


def _invalid_constant(_value):
    raise ProposalError("Invalid JSON number")


def _source_from_diff(patch):
    # Split on LF only. Unicode line separators in Java text are source bytes.
    lines = patch.split(b"\n")
    if not lines or lines[-1] != b"":
        raise ProposalError("Unterminated patch line")
    lines.pop()
    if lines[:2] != [b"diff --git a/" + SOURCE_PATH + b" b/" + SOURCE_PATH,
                     b"new file mode 100644"]:
        raise ProposalError("Expected one new regular ShortCode.java")
    pos = 2
    if len(lines) > pos and lines[pos].startswith(b"index "):
        # Git abbreviations in generated proposals are advisory. Artifact IDs
        # are always calculated from the actual admitted bytes.
        if not re.fullmatch(rb"index 0{4,64}\.\.[0-9a-f]{4,64}", lines[pos]):
            raise ProposalError("Invalid new-file index header")
        pos += 1
    if lines[pos:pos + 2] != [b"--- /dev/null", b"+++ b/" + SOURCE_PATH]:
        raise ProposalError("Invalid new-file paths")
    pos += 2
    if pos >= len(lines):
        raise ProposalError("Missing addition hunk")
    hunk = re.fullmatch(rb"@@ -0,0 \+1(?:,([1-9][0-9]{0,5}))? @@", lines[pos])
    if not hunk:
        raise ProposalError("Expected a single addition hunk starting at line one")
    count = int(hunk.group(1) or b"1")
    body = lines[pos + 1:]
    no_newline = bool(body and body[-1] == b"\\ No newline at end of file")
    if no_newline:
        body.pop()
    if len(body) != count:
        raise ProposalError("Hunk length does not match the patch body")

    chunks = []
    for line in body:
        if not line.startswith(b"+"):
            raise ProposalError("Expected added source lines only")
        content = line[1:]
        if re.search(rb"[\x00-\x08\x0a-\x1f\x7f]", content):
            raise ProposalError("Binary or control data in candidate")
        if content.endswith((b" ", b"\t")) or re.match(rb"^[ \t]* \t", content):
            raise ProposalError("Whitespace error in candidate")
        chunks.append(content)
    if not chunks[-1]:
        raise ProposalError("New blank line at end of candidate")
    source = b"\n".join(chunks) + (b"" if no_newline else b"\n")
    if len(source) > MAX_SOURCE_BYTES:
        raise ProposalError("Candidate source is too large")
    return source


def read_proposal(path) -> tuple[bytes, bytes]:
    """Read once and return (accepted UTF-8 source bytes, raw UTF-8 diff bytes).

    Raises ProposalError on an unreadable, oversized or invalid proposal.
    Supervisors must pass these returned bytes forward without reopening path.
    """
    try:
        # A FIFO opened normally could hang before the regular-file check.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ProposalError("Expected a regular proposal file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                payload = stream.read(MAX_PROPOSAL_BYTES + 1)
        finally:
            os.close(fd)
    except OSError as exc:
        raise ProposalError("Could not read proposal file") from exc
    if len(payload) > MAX_PROPOSAL_BYTES:
        raise ProposalError("Proposal is too large")
    try:
        record = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_fields,
                            parse_constant=_invalid_constant)
    except ProposalError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ProposalError("Invalid UTF-8 proposal JSON") from exc
    if not isinstance(record, dict) or record.get("fixture") != FIXTURE:
        raise ProposalError("Unexpected fixture")
    diff = record.get("candidateDiff")
    if not isinstance(diff, str):
        raise ProposalError("Missing candidate diff")
    try:
        patch = diff.encode("utf-8")
    except UnicodeError as exc:
        raise ProposalError("Invalid Unicode in candidate") from exc
    if len(patch) > MAX_DIFF_BYTES:
        raise ProposalError("Candidate diff is too large")
    return _source_from_diff(patch), patch


def main(argv):
    if len(argv) != 2:
        print("Usage: runner/check-candidate candidate-proposal.json", file=sys.stderr)
        return 2
    try:
        source, _ = read_proposal(argv[1])
    except ProposalError as exc:
        print(exc, file=sys.stderr)
        return 1
    header = b"blob " + str(len(source)).encode("ascii") + b"\x00"
    print("Candidate tree accepted:", hashlib.sha1(header + source).hexdigest())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
