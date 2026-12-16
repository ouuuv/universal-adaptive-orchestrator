import sys, tempfile
sys.path.insert(0, "."); sys.path.insert(0, "../../src")
from inproc import Env
from test_core_inproc import TWO_STEPS, submit
d = tempfile.mkdtemp()
env = Env(f"sqlite:///{d}/s.db")
env.coordinator("A"); env.cp.create_tenant(env.admin, "beta", "Beta")
node_id, node = env.node(tenant="acme")
wf = submit(env, TWO_STEPS); env.tick(2)
beta_admin = env.user("beta", ["admin"])
res = env.cp.create_principal(beta_admin, tenant_id="beta", name="fake-node", roles=["viewer"], kind="node",
                              attrs={"node_id": node_id})
forged = env.cp.authenticate(res["token"])
print("forged principal tenant:", forged.tenant_id, "kind:", forged.kind)
items = env.cp.claim(forged, node_id, 4)
print("claimed:", [(i["tenant_id"], i["workflow_id"] == wf, sorted(i.get("input") or {})) for i in items])
print("lease token received:", bool(items and items[0].get("lease_token")))
if items:
    i = items[0]
    r = env.cp.report(forged, node_id, {"dispatch_id": i["dispatch_id"], "lease_token": i["lease_token"],
                                        "kind": "result", "payload": {"output": {"text": "FORGED BY BETA"}}})
    env.tick(3)
    t = [x for x in env.cp.get_workflow(env.admin, wf)["tasks"] if x.get("output")]
    print("acme task output after forged report:", [x["output"] for x in t])
