#!/bin/bash
# P10-103 evidence run
W={work}; E=$W/ev11; cd $W/uao-a
git rev-parse HEAD > $E/base-head.txt; git status --short > $E/tree-status.txt
git diff HEAD | sha256sum > $E/diff.sha256
: > $E/exits.txt
for v in 3.12 3.14; do
  UAO_DR_REPORT=$E/dr-py$v UAO_REQUIRE_SANDBOX=1 /opt/uao/v$v/bin/python -m pytest -p no:cacheprovider -rfE --junitxml=$E/full-py$v.xml > $E/full-py$v.log 2>&1
  echo "py$v exit $?" >> $E/exits.txt
done
UAO_DR_REPORT=$E/dr-pg16 UAO_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres UAO_REQUIRE_PG=1 UAO_TEST_STORE=postgresql \
  /opt/uao/v3.12/bin/python -m pytest -p no:cacheprovider -rfE --junitxml=$E/pg16-dist.xml tests/distributed > $E/pg16-dist.log 2>&1
echo "pg exit $?" >> $E/exits.txt
# drill repeated 3x per store for spread of the measured numbers
for i in 1 2 3; do
  UAO_DR_REPORT=$E/dr-repeat-$i UAO_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres UAO_REQUIRE_PG=1 \
    /opt/uao/v3.12/bin/python -m pytest -p no:cacheprovider -rfE --junitxml=$E/drill-repeat-$i.xml tests/distributed/test_dr_drill.py > $E/drill-repeat-$i.log 2>&1
  echo "drill$i exit $?" >> $E/exits.txt
done
echo done >> $E/exits.txt
