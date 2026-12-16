# Local results

Tree: `src/` and `tests/` are identical to the commit that adds this file.

Environment: Linux 6.1.155; Python 3.12.15 / 3.14.8; PostgreSQL 16.16; `UAO_REQUIRE_SANDBOX=1` for the full runs.

| Run | Command | Tests | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|---|
| full-py3.12 | `UAO_REQUIRE_SANDBOX=1 /opt/uao/v3.12/bin/python -m pytest -p no:cacheprovider -rfE` | 556 | 377 | 0 | 0 | 179 |
| full-py3.14 | same with `/opt/uao/v3.14` | 556 | 377 | 0 | 0 | 179 |
| pg16-dist | `UAO_TEST_PG_URL=... UAO_REQUIRE_PG=1 UAO_TEST_STORE=postgresql python -m pytest -p no:cacheprovider -rfE tests/distributed` | 465 | 293 | 0 | 0 | 172 |

Skipped tests are the other store's parametrised cases: PostgreSQL-only cases in the SQLite runs, and SQLite-only cases in the PostgreSQL run. A missing dependency fails the run instead of skipping.

`first-run/full-py3.14.log` is the earlier py3.14 run, which had 5 failures. The test PKI was missing key identifiers; this was fixed in the test.

Local paths are replaced with `{work}`.
