#!/bin/bash
# PR #26 review follow-up: certificate binding of legacy nodes requires the cert to name the node
W={work}; E=$W/ev9; cd $W/uao-a
git rev-parse HEAD > $E/base-head.txt; git status --short > $E/tree-status.txt
git diff HEAD | sha256sum > $E/diff.sha256
: > $E/exits.txt
for v in 3.12 3.14; do
  UAO_REQUIRE_SANDBOX=1 /opt/uao/v$v/bin/python -m pytest -p no:cacheprovider -rfE --junitxml=$E/full-py$v.xml > $E/full-py$v.log 2>&1
  echo "py$v exit $?" >> $E/exits.txt
done
UAO_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres UAO_REQUIRE_PG=1 UAO_TEST_STORE=postgresql \
  /opt/uao/v3.12/bin/python -m pytest -p no:cacheprovider -rfE --junitxml=$E/pg16-dist.xml tests/distributed > $E/pg16-dist.log 2>&1
echo "pg exit $?" >> $E/exits.txt
echo done >> $E/exits.txt
