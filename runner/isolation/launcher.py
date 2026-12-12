#!/usr/bin/env python3
"""Compile or run a fixed Java profile in a fresh Debian x86-64 sandbox."""
import argparse
import contextlib
import ctypes as C
import errno
import os
import json
from pathlib import Path
import platform
import re
import resource
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time

JDK = Path('/usr/lib/jvm/java-21-openjdk-amd64')
PROBE = Path(__file__).resolve().parents[1] / 'Probe.java'
COMPILER = Path(__file__).resolve().with_name('Compile.java')
CORE = {'ShortCode.class', 'Probe.class'}
CLASS_NAME = re.compile(r'(?:Probe|ShortCode(?:\$[A-Za-z0-9_$]+)?)\.class', re.ASCII)
WORKSPACE_CORE = {'WorkspaceContract.class', 'ReviewerLinks.class', 'Destinations.class'}
WORKSPACE_NAME = re.compile(r'(?:WorkspaceContract|ReviewerLinks|Destinations)(?:\$[A-Za-z0-9_$]+)?\.class', re.ASCII)
WORKSPACE_SOURCES = ('WorkspaceContract.java', 'ReviewerLinks.java', 'Destinations.java')
MAX_INPUT = 131072
MAX_STDOUT = 131072
MAX_STDERR = 8192
MAX_CLASS = 131072
WALL_SECONDS = 15

# Permit filesystem operations only inside the private mount namespace.
# No sockets, fork/vfork, namespace creation, ptrace, BPF, io_uring or mount calls.
ALLOWED = """
access arch_prctl brk chdir clock_getres clock_gettime clock_nanosleep close
dup dup2 dup3 execve exit exit_group faccessat faccessat2 fchmod fcntl
fstat fstatfs fsync ftruncate futex futex_waitv getcwd getdents64 getegid geteuid
getgid getgroups getpid getppid getrandom getrlimit getrusage gettid gettimeofday getuid
ioctl lseek madvise membarrier mincore mkdir mkdirat mmap mprotect mremap munmap
nanosleep newfstatat open openat pipe pipe2 poll ppoll prctl pread64 prlimit64
pwrite64 read readlink readlinkat readv restart_syscall rseq rt_sigaction
rt_sigprocmask rt_sigreturn sched_getaffinity sched_getparam sched_getscheduler
sched_yield set_robust_list set_tid_address sigaltstack stat statfs statx
sysinfo tgkill times umask uname unlink unlinkat write writev
""".split()


class BoundaryError(Exception):
    pass


class Compare(C.Structure):
    _fields_ = [('arg', C.c_uint), ('op', C.c_uint), ('mask', C.c_uint64),
                ('value', C.c_uint64)]


def seccomp_filter(output):
    """Export libseccomp's native-architecture BPF. Fail if any rule is unavailable."""
    if platform.machine() != 'x86_64' or sys.platform != 'linux':
        raise BoundaryError('requires Linux x86-64')
    lib = C.CDLL('libseccomp.so.2')
    lib.seccomp_init.argtypes = [C.c_uint32]
    lib.seccomp_init.restype = C.c_void_p
    lib.seccomp_release.argtypes = [C.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [C.c_void_p, C.c_uint32, C.c_int,
                                            C.c_uint, C.POINTER(Compare)]
    lib.seccomp_export_bpf.argtypes = [C.c_void_p, C.c_int]
    deny = 0x00050000
    allow = 0x7fff0000
    ctx = lib.seccomp_init(deny | errno.EPERM)
    if not ctx:
        raise BoundaryError('cannot initialize seccomp')
    try:
        def add(name, action, comparison=None):
            number = lib.seccomp_syscall_resolve_name(name.encode('ascii'))
            if number < 0 or lib.seccomp_rule_add_array(
                    ctx, action, number, int(comparison is not None),
                    C.byref(comparison) if comparison is not None else None):
                raise BoundaryError('cannot configure seccomp syscall ' + name)
        for name in ALLOWED:
            add(name, allow)
        # glibc falls back to clone when clone3 reports ENOSYS. Only thread clones
        # sharing the existing thread group are useful here.
        add('clone3', deny | errno.ENOSYS)
        add('clone', allow, Compare(0, 7, 0x10000, 0x10000))
        if lib.seccomp_export_bpf(ctx, output.fileno()):
            raise BoundaryError('cannot export seccomp filter')
        output.seek(0)
    finally:
        lib.seccomp_release(ctx)


def regular_bytes(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > limit:
            raise BoundaryError('invalid input file')
        data = f.read(limit + 1)
        if len(data) > limit:
            raise BoundaryError('input exceeds limit')
        return data


def class_bytes(path):
    data = regular_bytes(path, MAX_CLASS)
    if not data.startswith(b'\xca\xfe\xba\xbe'):
        raise BoundaryError('missing compiled class')
    return data


def sandbox_args(stage, scratch, filter_fd, status_fd):
    # Ubuntu 26.04 may ship /usr/bin/env as the multi-call Rust coreutils
    # binary. Use the standalone GNU executable instead of exposing the
    # entire tool suite and its extra shared libraries inside the guest.
    env = Path('/usr/bin/gnuenv')
    if not env.exists():
        env = Path('/usr/bin/env')
    meta = env.stat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o6022:
        raise BoundaryError('expected a trusted system env executable')
    env_binary = env.read_bytes()
    if b'libsystemd.so.0' in env_binary:
        raise BoundaryError('install standalone GNU env (gnu-coreutils) for isolation')
    args = ['/usr/bin/unshare', '--user', '--map-root-user', '--net', '--',
            '/usr/bin/bwrap', '--unshare-pid', '--unshare-ipc', '--unshare-uts',
            '--as-pid-1', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
            '--json-status-fd', str(status_fd),
            '--clearenv', '--hostname', 'validator', '--size', '16777216', '--tmpfs', '/',
            '--dir', '/work', '--dir', '/classes/demo', '--dir', '/tmp',
            '--ro-bind', str(JDK / 'bin/java'), '/jdk/bin/java',
            '--ro-bind', str(env), '/clear-env',
            '--ro-bind', str(JDK / 'lib/libjli.so'), '/lib/x86_64-linux-gnu/libjli.so',
            '--ro-bind', '/etc/java-21-openjdk/jvm-amd64.cfg',
            '/etc/java-21-openjdk/jvm-amd64.cfg',
            '--ro-bind', '/etc/java-21-openjdk/security', '/etc/java-21-openjdk/security']
    # Expose only the module image, JVM and libraries used by this fixed command.
    # The JDK's process-launch helper and management tools are outside this list.
    for name in ('libjli.so', 'jvm.cfg', 'server/libjvm.so', 'modules', 'libjava.so',
                 'libjimage.so', 'libverify.so', 'libzip.so', 'libnio.so', 'libnet.so',
                 'tzdb.dat'):
        args += ['--ro-bind', str((JDK / 'lib' / name).resolve(strict=True)),
                 '/jdk/lib/' + name]
    args += ['--ro-bind', '/etc/java-21-openjdk/security/java.security',
             '/jdk/conf/security/java.security']
    libdir = Path('/usr/lib/x86_64-linux-gnu')
    libraries = ['libz.so.1', 'libstdc++.so.6', 'libm.so.6', 'libgcc_s.so.1',
                 'libc.so.6', 'libdl.so.2', 'libpthread.so.0', 'librt.so.1']
    if b'libselinux.so.1' in env_binary:
        libraries += ['libselinux.so.1', 'libpcre2-8.so.0']
    for lib in libraries:
        args += ['--ro-bind', str((libdir / lib).resolve(strict=True)),
                 '/lib/x86_64-linux-gnu/' + lib]
    args += ['--ro-bind', str((libdir / 'ld-linux-x86-64.so.2').resolve(strict=True)),
             '/lib64/ld-linux-x86-64.so.2']
    for dev in ('null', 'urandom', 'random'):
        args += ['--dev-bind', '/dev/' + dev, '/dev/' + dev]
    workspace = stage.startswith('workspace-')
    stage = stage.removeprefix('workspace-')
    if stage == 'compile':
        sources = WORKSPACE_SOURCES if workspace else ('ShortCode.java', 'Probe.java')
        for name in (*sources, 'Compile.java'):
            args += ['--ro-bind', str(scratch / name), '/work/' + name]
    else:
        args += ['--ro-bind', str(scratch / 'classes'), '/classes/demo']
    args += ['--remount-ro', '/', '--size', '8388608', '--tmpfs', '/tmp',
             '--seccomp', str(filter_fd), '--chdir', '/work', '--', '/clear-env', '-i', '/jdk/bin/java',
             '-Xint', '-Xms8m', '-Xmx80m', '-Xss512k', '-XX:+UseSerialGC',
             '-XX:ActiveProcessorCount=1', '-XX:MaxMetaspaceSize=96m',
             '-XX:CompressedClassSpaceSize=32m', '-XX:ReservedCodeCacheSize=24m',
             '-XX:+DisableAttachMechanism', '-XX:-UsePerfData',
             '-XX:ErrorFile=/dev/null', '-Djava.io.tmpdir=/tmp',
             '-Duser.home=/tmp', '-Dfile.encoding=UTF-8']
    if stage == 'compile':
        args += ['/work/Compile.java']
    else:
        args += ['--limit-modules', 'java.base', '-cp', '/classes',
                 'demo.WorkspaceContract' if workspace else 'demo.Probe']
    return args


def limits():
    for option, cap in [(resource.RLIMIT_CPU, 8),
                        (resource.RLIMIT_AS, 1024 * 1024 * 1024),
                        (resource.RLIMIT_NPROC, 64), (resource.RLIMIT_NOFILE, 64),
                        (resource.RLIMIT_FSIZE, MAX_CLASS), (resource.RLIMIT_CORE, 0)]:
        _, hard = resource.getrlimit(option)
        actual = cap if hard == resource.RLIM_INFINITY else min(cap, hard)
        resource.setrlimit(option, (actual, actual))


def bounded_child(args, data, filter_fd, status_fd):
    # exec is allowed for bubblewrap's initial JVM launch. fork, vfork and
    # non-thread clone are denied. No shell, helper binaries or host /proc mount.
    p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env={}, start_new_session=True,
                         preexec_fn=limits, pass_fds=(filter_fd, status_fd))
    captured = {p.stdout: bytearray(), p.stderr: bytearray()}
    deadline = time.monotonic() + WALL_SECONDS
    try:
        with selectors.DefaultSelector() as sel:
            for stream in captured:
                sel.register(stream, selectors.EVENT_READ)
            if data:
                sel.register(p.stdin, selectors.EVENT_WRITE)
            else:
                p.stdin.close()
            while sel.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BoundaryError('wall-clock limit exceeded')
                for key, _ in sel.select(remaining):
                    stream = key.fileobj
                    if stream is p.stdin:
                        try:
                            data = data[os.write(stream.fileno(), data[:4096]):]
                        except BrokenPipeError:
                            data = b''
                        if not data:
                            sel.unregister(stream)
                            stream.close()
                    else:
                        chunk = os.read(stream.fileno(), 8192)
                        if not chunk:
                            sel.unregister(stream)
                            continue
                        captured[stream].extend(chunk)
                        cap = MAX_STDOUT if stream is p.stdout else MAX_STDERR
                        if len(captured[stream]) > cap:
                            raise BoundaryError('child output limit exceeded')
        status = p.wait(timeout=max(0, deadline - time.monotonic()))
        return status, bytes(captured[p.stdout]), bytes(captured[p.stderr])
    finally:
        if p.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        for stream in (p.stdin, p.stdout, p.stderr):
            stream.close()


def require_completed_guest(raw, status):
    # bwrap writes these events on a separate descriptor closed before guest exec.
    # A setup/exec failure can have a child-pid event but lacks a final exit event.
    try:
        lines = raw.splitlines()
        if len(raw) <= 4096 and len(lines) == 2:
            started, exited = (json.loads(line) for line in lines)
            required = ('child-pid', 'mnt-namespace', 'pid-namespace')
            if (isinstance(started, dict) and all(
                    type(started.get(key)) is int and started[key] > 0
                    for key in required) and isinstance(exited, dict)
                    and type(exited.get('exit-code')) is int
                    and exited['exit-code'] == status):
                return
    except (ValueError, UnicodeError):
        pass
    raise BoundaryError('missing confirmed sandbox start and exit')


def checked_names(names, workspace=False):
    names = list(names)
    core, pattern = (WORKSPACE_CORE, WORKSPACE_NAME) if workspace else (CORE, CLASS_NAME)
    if (len(names) > 32 or not core.issubset(names) or len(names) != len(set(names))
            or any(not pattern.fullmatch(name) for name in names)):
        raise BoundaryError('invalid compiled class set')
    return names


def decode_classes(data, workspace=False):
    # The trusted Java adapter uses DataOutputStream's big-endian integer framing.
    # Supported class names are ASCII, a strict subset of modified UTF-8.
    offset = 0

    def take(size):
        nonlocal offset
        result = data[offset:offset + size]
        if len(result) != size:
            raise BoundaryError('truncated compiler output')
        offset += size
        return result

    def integer(size):
        return int.from_bytes(take(size), 'big')

    count = integer(4)
    if count < 2 or count > 32:
        raise BoundaryError('invalid compiler output count')
    classes = {}
    for _ in range(count):
        try:
            name = take(integer(2)).decode('ascii')
        except UnicodeError as exc:
            raise BoundaryError('unsupported class filename') from exc
        contents = take(integer(4))
        if (name in classes or not (WORKSPACE_NAME if workspace else CLASS_NAME).fullmatch(name)
                or not contents.startswith(b'\xca\xfe\xba\xbe')):
            raise BoundaryError('invalid compiler output record')
        classes[name] = contents
    checked_names(classes, workspace)
    if offset != len(data):
        raise BoundaryError('trailing compiler output')
    return classes


def execute(stage, job, data, *, workspace=False):
    with tempfile.TemporaryDirectory(dir=job, prefix='.isolation-') as tmp:
        scratch = Path(tmp)
        output = job / 'demo'
        if stage == 'compile':
            if os.path.lexists(output):
                raise BoundaryError('compile needs a fresh destination')
            sources = ([(name, job / name) for name in WORKSPACE_SOURCES] if workspace else
                       [('ShortCode.java', job / 'ShortCode.java'), ('Probe.java', PROBE)])
            for name, source in [*sources, ('Compile.java', COMPILER)]:
                (scratch / name).write_bytes(regular_bytes(source, 65536))
        else:
            if output.is_symlink() or not output.is_dir():
                raise BoundaryError('missing class directory')
            classes = scratch / 'classes'
            classes.mkdir(mode=0o700)
            size = 0
            for name in checked_names((path.name for path in output.iterdir()), workspace):
                value = class_bytes(output / name)
                size += len(value)
                if size > MAX_STDOUT:
                    raise BoundaryError('class set exceeds byte budget')
                (classes / name).write_bytes(value)
        with tempfile.TemporaryFile() as filt, tempfile.TemporaryFile() as lifecycle:
            seccomp_filter(filt)
            args = sandbox_args('workspace-' + stage if workspace else stage,
                                scratch, filt.fileno(), lifecycle.fileno())
            status, out, err = bounded_child(args, data, filt.fileno(), lifecycle.fileno())
            lifecycle.seek(0)
            require_completed_guest(lifecycle.read(4097), status)
        if status in (128 + signal.SIGKILL, 128 + signal.SIGXCPU,
                      128 + signal.SIGXFSZ):
            raise BoundaryError('child terminated at resource limit')
        if status == 0 and stage == 'compile':
            # Publish the complete validated class set in a single rename.
            with tempfile.TemporaryDirectory(dir=job, prefix='.classes-') as staging:
                publish = Path(staging) / 'demo'
                publish.mkdir(mode=0o700)
                for name, contents in decode_classes(out, workspace).items():
                    (publish / name).write_bytes(contents)
                os.rename(publish, output)
            out = b''
        return status, out, err


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('compile', 'run'))
    parser.add_argument('--workspace', action='store_true')
    parser.add_argument('job', type=Path)
    args = parser.parse_args()
    try:
        data = sys.stdin.buffer.read(MAX_INPUT + 1) if args.stage == 'run' else b''
        if len(data) > MAX_INPUT:
            raise BoundaryError('batch exceeds input limit')
        status, out, err = execute(args.stage, args.job.resolve(strict=True), data, workspace=args.workspace)
        sys.stdout.buffer.write(out)
        sys.stderr.buffer.write(err)
        return 0 if status == 0 else 1
    except (BoundaryError, OSError, subprocess.TimeoutExpired) as exc:
        print('isolation: ' + str(exc), file=sys.stderr)
        return 125


if __name__ == '__main__':
    sys.exit(main())
