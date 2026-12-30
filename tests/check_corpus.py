"""Does every recorded real failure get the right cause, and a healthy run none?  (needs the lab workspaces for fixes)"""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from rosmedic.engine import diagnose, roots
from rosmedic.reader import Reader
from rosmedic.workspace import Workspace

bad = 0
for meta in sorted((Path(__file__).parent / "corpus").glob("*.json")):
    info = json.loads(meta.read_text())
    ws = Workspace(info["workspace"] if Path(info["workspace"]).is_dir() else None, info["distro"])
    log = Reader().read_file(meta.with_suffix(".log"))
    found = diagnose(log, ws, info["command"])
    top = roots(found)
    names = [f.rule for f in top]
    ok = names == ([info["cause"]] if info["cause"] else [])
    bad += not ok
    fixes = [x.title for f in top[:1] for x in f.fixes]
    print(f"{'ok ' if ok else 'BAD'} {info['id']:30} {info['cause']:24} got {names} {top[0].confidence.name if top else ''} fixes={fixes}")
    if not ok or "-v" in sys.argv:
        for f in found: print("      ", f.id[:70], "<-", f.because_of, "|", f.cause[:150])
print("wrong:", bad)
