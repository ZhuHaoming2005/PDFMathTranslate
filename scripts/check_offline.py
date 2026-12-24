"""Exercise native ZIP export, restoration and model initialization without network I/O."""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

LOCAL_ONLY = """
import sys
def deny(event, args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'socket.sendto'}:
        raise RuntimeError(f'offline test attempted {event}')
sys.addaudithook(deny)
from pdftrans.cli.main import main
main()
"""


def verify(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    cli = [sys.executable, "-c", LOCAL_ONLY]
    subprocess.run([*cli, "assets", "export", str(path)], check=True)
    with tempfile.TemporaryDirectory(dir=path) as blank:
        env = dict(os.environ, HOME=blank, USERPROFILE=blank)
        subprocess.run([*cli, "assets", "import", str(path)], env=env, check=True)
        subprocess.run([*cli, "doctor"], env=env, check=True)
        restored = Path(blank) / ".cache/babeldoc"
        files = [p for p in restored.rglob("*") if p.is_file()]
        print(len(files), "restored files,", sum(p.stat().st_size for p in files), "bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    verify(parser.parse_args().output)
