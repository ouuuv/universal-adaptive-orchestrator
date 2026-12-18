#!/usr/bin/env bash
# CR-0007 registration checks: positive (builds, audits clean) and negative (the build tool rejects broken variants
# of the same addition). Run from the repository root; restores active_changes.yaml after each mutant.
set -u
f=roadmap/active_changes.yaml; cp "$f" /tmp/ac.orig
echo "== positive"; python3 tools/build_active_roadmap.py --check; echo "rc=$?"
python3 tools/roadmap_audit.py roadmap/ROADMAP.active.csv --json | python3 -c 'import json,sys;print("audit ok",json.load(sys.stdin)["ok"])'
python3 -c 'import csv;r=list(csv.DictReader(open("roadmap/ROADMAP.active.csv",encoding="utf-8")));print("items",len(r));print([x["status"] for x in r if x["work_id"]=="UAO-P06-111"])'
mut() { echo "== mutant: $1"; python3 - "$2" "$3" <<'P'
import sys; p="roadmap/active_changes.yaml"; s=open(p,encoding="utf-8").read(); assert sys.argv[1] in s; open(p,"w",encoding="utf-8").write(s.replace(sys.argv[1],sys.argv[2],1))
P
  msg=$(python3 tools/build_active_roadmap.py 2>&1); rc=$?; cp /tmp/ac.orig "$f"; git checkout -q -- roadmap/ROADMAP.active.csv; echo "  ${msg:0:160}"
  [ $rc -ne 0 ] && echo "rejected (rc=$rc) KILLED" || echo "accepted SURVIVED"; }
mut "unknown dependency" "dependencies: [UAO-P06-102], owner: \"مهندس المنصة\"" "dependencies: [UAO-P06-999], owner: \"مهندس المنصة\""
mut "duplicate work id" "work_id: UAO-P06-111," "work_id: UAO-P06-110,"
mut "dependency cycle" "dependencies: [UAO-P06-102], owner: \"مهندس المنصة\"" "dependencies: [UAO-P06-102, UAO-P06-111], owner: \"مهندس المنصة\""
