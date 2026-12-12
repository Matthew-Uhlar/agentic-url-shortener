"""Fixed command on the gateway. Bridge a private operator's standard streams to one desk."""
import argparse
from pathlib import Path
import socket
import sys

LIMIT = 1_200_000


def forward(path):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(path))
        with sock.makefile("rb") as replies:
            while True:
                payload = sys.stdin.buffer.readline(LIMIT + 1)
                if len(payload) > LIMIT or not payload.endswith(b"\n"):
                    return
                sock.sendall(payload)
                response = replies.readline(LIMIT + 1)
                if len(response) > LIMIT or not response.endswith(b"\n"):
                    return
                sys.stdout.buffer.write(response)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("socket", type=Path)
    forward(parser.parse_args().socket)
