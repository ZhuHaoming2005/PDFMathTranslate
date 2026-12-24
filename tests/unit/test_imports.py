import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src/pdftrans"


@pytest.mark.parametrize(
    "command",
    [
        "import pdftrans",
        "from pdftrans import translate, JobOptions",
        "from pdftrans.cli.main import main; main()",
    ],
)
def test_import_and_help_have_no_side_effects(tmp_path, command):
    script = """
import os, sys
def audit(name,args):
    if name.startswith(("sqlite3.connect","socket.connect","socket.getaddrinfo","socket.sendto")):
        raise AssertionError(name)
    if name == "import" and args[0].split(".")[0] == "babeldoc":
        raise AssertionError("engine eagerly loaded")
    if name == "open" and isinstance(args[0],str) and args[0].startswith(os.environ["HOME"]):
        if args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT):
            raise AssertionError("home written")
sys.addaudithook(audit)
sys.argv=["pdftrans","--help"]
try:
    EXECUTE
except SystemExit as e:
    assert e.code == 0
assert not any(k.split('.')[0] == 'babeldoc' for k in sys.modules)
""".replace("EXECUTE", command)
    env = {
        **os.environ,
        **dict.fromkeys(
            [
                "HOME",
                "USERPROFILE",
                "XDG_CONFIG_HOME",
                "XDG_DATA_HOME",
                "XDG_CACHE_HOME",
                "APPDATA",
                "LOCALAPPDATA",
            ],
            str(tmp_path),
        ),
    }
    result = subprocess.run(
        [sys.executable, "-B", "-c", script], env=env, cwd=tmp_path, capture_output=True
    )
    assert result.returncode == 0, result.stderr
    assert not list(tmp_path.iterdir())


def test_babeldoc_isolation():
    root = SOURCE.parents[1]
    files = (
        p for folder in (SOURCE, root / "scripts", root / "tests") for p in folder.rglob("*.py*")
    )
    for path in files:
        if path.suffix not in {".py", ".pyw"}:
            continue
        if path.is_relative_to(SOURCE / "engine/babeldoc"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(name.name.split(".")[0] == "babeldoc" for name in node.names), path
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "babeldoc", path
            elif (
                isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
            ):
                if (
                    getattr(node.func, "id", "") in {"__import__", "import_module"}
                    or getattr(node.func, "attr", "") == "import_module"
                ):
                    assert not str(node.args[0].value).startswith("babeldoc"), path


@pytest.mark.parametrize("name", ["src/pdftrans/__main__.py", "scripts/windows/launcher.pyw"])
def test_spawn_does_not_start_another_server_or_browser(name, tmp_path):
    entry = SOURCE.parents[1] / name
    script = """
import runpy,sys
def audit(name, args):
    if name.startswith(("socket.bind","socket.connect","sqlite3.connect","subprocess.Popen","webbrowser.open")):
        raise AssertionError(name)
sys.addaudithook(audit)
runpy.run_path(sys.argv[1],run_name="__mp_main__")
assert not any(module in sys.modules for module in ("uvicorn","babeldoc","webbrowser"))
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, entry], capture_output=True, cwd=tmp_path, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert not list(tmp_path.iterdir())
