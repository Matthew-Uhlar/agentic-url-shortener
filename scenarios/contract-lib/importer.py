"""Import a file out of a tree that untrusted code could write to.

The source path is opened one component at a time with directory file descriptors and
O_NOFOLLOW (so a symlink at ANY component, parent or leaf, is refused), the leaf must be
a regular file no larger than a cap, and its bytes are copied into a trusted directory
(created with O_EXCL) while being hashed. Callers then use exactly that copy.
"""
import hashlib
import os
import stat

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class ImportRefused(ValueError):
    """The source is missing, not a regular file, reached through a link, or too large."""


def _components(relative):
    parts = relative.split("/")
    if not relative or relative.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise ImportRefused("bad relative path")
    return parts


def open_beneath(root, relative):
    """fd of root/relative, every component opened with O_NOFOLLOW. Caller closes it."""
    parts = _components(relative)
    try:
        fd = os.open(root, DIR_FLAGS)
    except OSError as exc:
        raise ImportRefused(f"cannot open root ({exc.strerror})") from exc
    try:
        for part in parts[:-1]:
            try:
                nxt = os.open(part, DIR_FLAGS, dir_fd=fd)
            except OSError as exc:
                raise ImportRefused(f"{part}: not a plain directory ({exc.strerror})") from exc
            os.close(fd)
            fd = nxt
        try:
            leaf = os.open(parts[-1], FILE_FLAGS, dir_fd=fd)
        except OSError as exc:
            raise ImportRefused(f"{parts[-1]}: cannot open without following links "
                                f"({exc.strerror})") from exc
        return leaf
    finally:
        os.close(fd)


def import_file(root, relative, dest, cap):
    """Copy root/relative to dest (new file, mode 0644); return (sha256 hex, size)."""
    src = open_beneath(root, relative)
    try:
        info = os.fstat(src)
        if not stat.S_ISREG(info.st_mode):
            raise ImportRefused("not a regular file")
        if info.st_size > cap:
            raise ImportRefused(f"larger than {cap} bytes")
        out = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                      0o644)
        digest, size = hashlib.sha256(), 0
        try:
            while True:
                chunk = os.read(src, 1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > cap:
                    raise ImportRefused(f"grew beyond {cap} bytes while copying")
                digest.update(chunk)
                os.write(out, chunk)
        except BaseException:
            os.close(out)
            os.unlink(dest)
            raise
        os.close(out)
        return digest.hexdigest(), size
    finally:
        os.close(src)


def list_regular(root, relative, suffix, limit):
    """Names of regular files ending in suffix directly inside root/relative (no links)."""
    parts = _components(relative)
    fd = os.open(root, DIR_FLAGS)
    try:
        for part in parts:
            try:
                nxt = os.open(part, DIR_FLAGS, dir_fd=fd)
            except OSError:
                return []
            os.close(fd)
            fd = nxt
        names = []
        for name in sorted(os.listdir(fd)):
            if not name.endswith(suffix) or name.startswith("."):
                continue
            try:
                meta = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(meta.st_mode):
                names.append(name)
            if len(names) >= limit:
                break
        return names
    finally:
        os.close(fd)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
