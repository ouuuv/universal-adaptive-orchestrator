import subprocess, pathlib, sys
S="src/uao/distributed/server.py"; C="src/uao/distributed/control.py"
muts={
 "M1 submit_workflow admits approver": (C,'if not actor.has("admin", "operator", "submitter"):\n            raise','if not actor.has("admin", "operator", "submitter", "approver"):\n            raise'),
 "M2 audit_list via Name arg": (S,'if not p.has("admin", "auditor"):','OPS = "operator"\n        if not p.has("admin", "auditor", OPS):'),
 "M3 audit_list via .roles": (S,'if not p.has("admin", "auditor"):','if not (p.has("admin", "auditor") or "operator" in p.roles):'),
 "M4 default approvers widened": (C,'s.get("approvers") or ["approver"]','s.get("approvers") or ["approver", "submitter"]'),
 "M5 audit guard does not raise": (S,'if not p.has("admin", "auditor"):\n            raise Forbidden("forbidden")','if not p.has("admin", "auditor"):\n            pass'),
}
for name,(path,a,b) in muts.items():
    p=pathlib.Path(path); orig=p.read_text()
    assert a in orig, name
    p.write_text(orig.replace(a,b,1))
    try:
        r=subprocess.run([sys.executable,"-m","pytest","-q","-p","no:cacheprovider","-x","tests/test_personas.py"],capture_output=True,text=True,env={"PYTHONPATH":"src","PATH":"/usr/bin:/bin"})
        line=[l for l in r.stdout.splitlines() if "Unreadable" in l or "FAILED" in l or "Error" in l][:1]
        print(f"{name}: {'CAUGHT' if r.returncode else 'NOT CAUGHT'} rc={r.returncode} {line[0][:160] if line else ''}")
    finally:
        p.write_text(orig)
