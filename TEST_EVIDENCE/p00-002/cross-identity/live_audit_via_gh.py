"""Run the audit against the live repository using the `gh` CLI as the HTTP fetcher (read-only GETs)."""
import subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
import cross_identity_review as cir

def fetch(url):
    path = url.removeprefix("https://api.github.com/")
    r = subprocess.run(["gh", "api", "-i", path], capture_output=True)
    head, _, body = r.stdout.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    status = int(lines[0].split()[1]) if lines and lines[0].startswith("HTTP") else 0
    headers = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:])}
    return status, headers, body

sys.exit(cir.main(["audit", "--repo", "ouuuv/universal-adaptive-orchestrator", *sys.argv[1:]], fetch=fetch))
