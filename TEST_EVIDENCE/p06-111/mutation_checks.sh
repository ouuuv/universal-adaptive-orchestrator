#!/usr/bin/env bash
# UAO-P06-111 mutation checks: remove each enforcement call site (one at a time) and require that
# tests/test_schema_enforcement.py fails. Run from the repository root with the dev venv active.
set -u
run() { f=$1; old=$2; new=$3; cp "$f" /tmp/uao_mut_orig
  python3 -c "import sys;p,o,n=sys.argv[1:];s=open(p).read();assert s.count(o)==1,(p,o);open(p,'w').write(s.replace(o,n))" "$f" "$old" "$new" || { echo "NOAPPLY $f :: $old"; return; }
  r=$(python -m pytest -q -p no:cacheprovider tests/test_schema_enforcement.py -W ignore 2>&1 | grep -c '^FAILED'); cp /tmp/uao_mut_orig "$f"
  echo "$( [ "$r" -gt 0 ] && echo KILLED || echo SURVIVED ) ($r failing) :: $f :: ${old:0:70}"; }
run src/uao/delegation.py '        check_operation_input(record.manifest, task.operation, task.input)' '        pass'
run src/uao/delegation.py '            errors = check_operation_output(record.manifest, task.operation, envelope.output)' '            errors = []'
run src/uao/distributed/worker.py '            check_operation_input(manifest, item["operation"], payload)' '            pass'
run src/uao/distributed/worker.py '            errors = check_operation_output(manifest, item["operation"], output)' '            errors = []'
run src/uao/distributed/worker.py '                errors = check_operation_output(manifest, item["operation"], decision.get("result"))' '                errors = []'
run src/uao/importer.py '            check_operation_input(manifest, operation, payload or {})' '            pass'
run src/uao/importer.py '            out_errors = check_operation_output(manifest, operation, env.output) if env.status == "succeeded" else []' '            out_errors = []'
run src/uao/validation.py '    return cls(schema, registry=referencing.Registry())' '    return cls(schema)'
run src/uao/validation.py '        raise SchemaUnusable(f"unresolvable $ref: {exc}"[:300]) from exc' '        return []'
# PR #53 review LOW-1: the connector must not be created before the input check
run src/uao/distributed/worker.py '        payload = item.get("input") or {}
' '        self.connectors.create(manifest)
        payload = item.get("input") or {}
'
