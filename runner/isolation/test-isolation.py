#!/usr/bin/env python3
"""Local boundary regressions using a benign Java fixture and the real trusted Probe."""
import argparse
import base64
import json
import os
import select
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher

SOURCE = '''
package demo;
public final class ShortCode {
    private static final class Helper { static boolean works() { return true; } }
    public static boolean isValid(String value) {
        try {
            if (value.equals("socket")) {
                try (var s = java.nio.channels.SocketChannel.open()) { return false; }
                catch (java.io.IOException denied) { return true; }
                catch (ExceptionInInitializerError denied) {
                    return denied.getCause() instanceof java.io.IOException
                        && denied.getCause().getMessage().contains("Operation not permitted");
                }
            }
            if (value.equals("process")) {
                try { return new ProcessBuilder("/jdk/bin/java", "-version").start().waitFor() < 0; }
                catch (java.io.IOException denied) { return true; }
            }
            if (value.equals("visibility")) {
                return !java.nio.file.Files.exists(java.nio.file.Path.of(CANARY))
                    && !java.nio.file.Files.exists(java.nio.file.Path.of("/proc/1/environ"))
                    && !java.nio.file.Files.exists(java.nio.file.Path.of("/etc/passwd"))
                    && System.getenv().isEmpty();
            }
            if (value.equals("threads")) {
                try {
                    for (int i = 0; i < 96; i++) {
                        Thread t = new Thread(() -> {
                            try { Thread.sleep(30000); } catch (InterruptedException ignored) {}
                        });
                        t.setDaemon(true);
                        t.start();
                    }
                    return false;
                } catch (OutOfMemoryError exhausted) { return true; }
            }
            if (value.equals("wait")) { Thread.sleep(30000); }
            if (value.equals("loud")) { System.out.write(new byte[150000]); }
            return Helper.works();
        } catch (Exception unexpected) { return false; }
    }
}
'''


class Isolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.job = Path(cls.tmp.name)
        canary = cls.job / 'private-host-canary'
        canary.write_text('parent only')
        (cls.job / 'ShortCode.java').write_text(SOURCE.replace('CANARY', json.dumps(str(canary))))
        result = launcher.execute('compile', cls.job, b'')
        if result != (0, b'', b''):
            raise AssertionError(result)

    def run_case(self, name):
        challenge = b'0123456789abcdef0123456789abcdef'
        request = challenge + b'\t' + base64.b64encode(name.encode()) + b'\n'
        return launcher.execute('run', self.job, request)

    def test_nested_class_and_guest_controls(self):
        self.assertTrue((self.job / 'demo/ShortCode$Helper.class').is_file())
        for name in ('ordinary', 'visibility', 'socket', 'process'):
            with self.subTest(name=name):
                self.assertEqual(self.run_case(name),
                                 (0, b'0123456789abcdef0123456789abcdef\ttrue\n', b''))

    def test_thread_limit(self):
        status, out, err = self.run_case('threads')
        self.assertEqual(status, 0)
        # HotSpot may explain EAGAIN on stdout while the candidate reports exhaustion.
        self.assertTrue(out.endswith(b'0123456789abcdef0123456789abcdef\ttrue\n'), (out, err))

    def test_output_cap_and_wall_time_cleanup(self):
        with self.assertRaisesRegex(launcher.BoundaryError, 'output limit'):
            self.run_case('loud')
        # Observe the guest PID through bwrap's trusted descriptor before killing
        # the supervisor. A readable pidfd independently confirms guest exit.
        state = {}
        actual_args = launcher.sandbox_args
        actual_select = launcher.selectors.DefaultSelector.select

        def observe_args(stage, scratch, filter_fd, status_fd):
            state['fd'] = status_fd
            return actual_args(stage, scratch, filter_fd, status_fd)

        def observe_select(selector, timeout):
            events = actual_select(selector, timeout)
            raw = os.pread(state['fd'], 4096, 0)
            if raw.endswith(b'\n') and 'pidfd' not in state:
                pid = json.loads(raw.splitlines()[0])['child-pid']
                state['pidfd'] = os.pidfd_open(pid)
            return events

        with mock.patch.object(launcher, 'WALL_SECONDS', 1), \
                mock.patch.object(launcher, 'sandbox_args', observe_args), \
                mock.patch.object(launcher.selectors.DefaultSelector, 'select', observe_select):
            with self.assertRaisesRegex(launcher.BoundaryError, 'wall-clock'):
                self.run_case('wait')
        self.assertIn('pidfd', state)
        try:
            ready, _, _ = select.select([state['pidfd']], [], [], 2)
            self.assertEqual(ready, [state['pidfd']], 'guest still alive after deadline')
        finally:
            os.close(state['pidfd'])
        self.assertEqual(list(self.job.glob('.isolation-*')), [])

    def test_unavailable_mount_has_no_guest_exit(self):
        with mock.patch.object(launcher, 'JDK', self.job / 'missing'):
            with self.assertRaises((OSError, launcher.BoundaryError)):
                self.run_case('ordinary')
        true_args = launcher.sandbox_args
        def missing_mount(*args):
            command = true_args(*args)
            command[command.index('/jdk/bin/java') - 1] = str(self.job / 'missing')
            return command
        with mock.patch.object(launcher, 'sandbox_args', missing_mount):
            with self.assertRaisesRegex(launcher.BoundaryError, 'confirmed sandbox'):
                self.run_case('ordinary')

    def test_syntax_error_publishes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp)
            (job / 'ShortCode.java').write_text('package demo; public final class {')
            status, _, err = launcher.execute('compile', job, b'')
            self.assertNotEqual(status, 0)
            self.assertTrue(err)
            self.assertFalse((job / 'demo').exists())
            self.assertEqual(list(job.glob('.isolation-*')), [])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--probe', type=Path, default=launcher.PROBE)
    args = parser.parse_args()
    launcher.PROBE = args.probe.resolve(strict=True)
    unittest.main(argv=[sys.argv[0]], verbosity=2)
