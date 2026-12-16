#!/bin/bash
: > {work}/ev10/exits.txt
cd {work}/wt27
E={work}/ev10
git rev-parse HEAD > $E/base-head.txt; git status --short > $E/tree-status.txt; git diff HEAD | sha256sum > $E/diff.sha256
for v in 3.12 3.14; do
  UAO_REQUIRE_SANDBOX=1 /opt/uao/v$v/bin/python -m pytest -p no:cacheprovider -rfE --junitxml=$E/full-py$v.xml > $E/full-py$v.log 2>&1; echo "py$v exit $?" >> $E/exits.txt
done
UAO_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres UAO_REQUIRE_PG=1 UAO_TEST_STORE=postgresql /opt/uao/v3.12/bin/python -m pytest -p no:cacheprovider -rfE tests/distributed --junitxml=$E/pg16-dist.xml > $E/pg16-dist.log 2>&1; echo "pg exit $?" >> $E/exits.txt
UAO_TEST_PG_URL=postgresql://postgres:postgres@localhost:5432/postgres UAO_REQUIRE_PG=1 UAO_REQUIRE_BROWSER=1 UAO_UI_SCREENSHOTS=$E/screenshots /opt/uao/v3.12ui/bin/python -m pytest -p no:cacheprovider -rfE tests/distributed/test_admin_console_browser.py tests/distributed/test_admin_console.py --junitxml=$E/admin-ui.xml > $E/admin-ui.log 2>&1; echo "ui exit $?" >> $E/exits.txt
echo done >> $E/exits.txt
