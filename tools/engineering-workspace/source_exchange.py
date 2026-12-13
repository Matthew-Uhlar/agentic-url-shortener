"""One private directory per run. Operator and worker own separate, unlinked views."""
import json
import os
from pathlib import Path
import stat
import time

from source_flow import check, unique

ROOT = Path(__file__).resolve().parents[2]


def validate(directory, *, empty=False):
    path = directory.absolute()
    check(path.resolve(strict=True) == path and not path.is_relative_to(ROOT))
    info = path.lstat()
    check(stat.S_ISDIR(info.st_mode) and (os.name != "posix" or (
        info.st_uid == os.getuid() and not info.st_mode & 0o077)),
        "Use a new owner-only exchange outside the checkout.")
    if empty:
        check(not any(path.iterdir()), "Use a new empty exchange for every run.")


def read_bytes(path, limit):
    validate(path.parent)
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit)
    if os.name == "posix":
        check(info.st_uid == os.getuid() and not info.st_mode & 0o077)
    with path.open("rb") as src:
        check(os.path.samestat(info, os.fstat(src.fileno())))
        data = src.read(limit + 1)
    check(len(data) == info.st_size)
    return data


def read_json(path, limit):
    return json.loads(read_bytes(path, limit), object_pairs_hook=unique)


def available(directory, deadline):
    validate(directory)
    if directory.name == "revision-2":
        validate(directory.parent)
        check(not os.path.lexists(directory.parent/"cancel.json"), "The operator stopped this session.")
    check(time.monotonic() < deadline and not os.path.lexists(directory/"cancel.json"),
          "The operator stopped this run or its deadline expired.")
