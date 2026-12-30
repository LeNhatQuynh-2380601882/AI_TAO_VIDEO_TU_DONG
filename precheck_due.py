"""Orca automation precheck: exit 0 only when at least one queued job is due now."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
PY = VENV_PY if VENV_PY.exists() else Path(sys.executable)

proc = subprocess.run(
    [str(PY), str(ROOT / "cli.py"), "queue", "--due-only", "--json"],
    capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT,
)
try:
    due = json.loads(proc.stdout or "[]")
except json.JSONDecodeError:
    sys.exit(2)
sys.exit(0 if proc.returncode == 0 and due else 1)
