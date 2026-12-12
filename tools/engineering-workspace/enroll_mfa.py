"""Enroll or rotate an administrator's authenticator on a private operator TTY.

Run with --home pointing at the existing private account directory. Never use
a recorded or shared terminal. No web route, command-line secret or reset
token is provided. Rotation requires the current password and authenticator.
The same private enrollment is required before hosting a single-account
Workshop. Enrolling an administrator does not enable provider access.
"""
import argparse
import getpass
import os
from pathlib import Path
import sys
import warnings

from accounts import Accounts, Denied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    home = args.home.expanduser().absolute()
    if (home.resolve().is_relative_to(Path(__file__).resolve().parents[2])
            or not (home / "accounts.sqlite3").is_file()):
        parser.error("Choose the existing private account directory outside the checkout.")
    if not all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)):
        parser.error("Use a private, unrecorded interactive terminal.")
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        accounts = Accounts(home)
        username = input("Administrator username: ").strip()
        password = getpass.getpass("Password: ")
        current = getpass.getpass("Current code (blank for first enrollment): ")

        def confirm(secret):
            # Write only to the controlling terminal, never stdout or a log.
            with open("/dev/tty", "w", encoding="ascii", buffering=1) as tty:
                try:
                    tty.write("\x1b[?1049h\x1b[2J\x1b[H")
                    tty.write("Enter this key in your authenticator app within five minutes.\n")
                    tty.write("Time based, SHA1, 6 digits, 30 seconds\n" + secret + "\n")
                    return getpass.getpass("New code: ", stream=tty)
                finally:
                    tty.write("\x1b[2J\x1b[H\x1b[?1049l")

        accounts.enroll_admin(username, password, confirm, current_otp=current)
    except (Denied, getpass.GetPassWarning, OSError, EOFError, KeyboardInterrupt):
        sys.exit("Enrollment unsuccessful. Check current credentials, permissions and system time.")
    print("Enrollment complete. Previous sessions revoked. Use the next code to sign in.")


if __name__ == "__main__":
    main()
