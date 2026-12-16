# Admin console: stale async render overwrote the current view

**Found:** PR #35, CI run 49889515407, job `admin-ui-smoke`, test
`test_admin_console_smoke_on_the_real_api[postgresql]`: `Locator.fill: Timeout 30000ms exceeded` waiting for
`dom-tenant` (excerpt in `ci-49889515407-excerpt.txt`). PR #35 does not touch the UI. The same test passed on
SQLite and on main (76319e4).

**Cause:** `render()` in `src/uao/web/admin.js` is async and had no notion of being superseded. After the
undrain click, the nodes view was still rendering when the test navigated to `#domain`. The domain render
finished first, then the late nodes render replaced it. The same race existed across sign-out: a render in
flight could repaint the previous session's data after the view was cleared.

**Fix:** each `render()` call takes a sequence number, and only the latest may write to the DOM. `signOut()`
advances the sequence.

**Regression test:** `tests/distributed/test_admin_console_browser.py::test_a_slow_earlier_view_never_overwrites_the_current_one`.
It forces the ordering by holding the `/v1/nodes` response (Playwright route) until the newer view has
rendered, then releases it. It covers both navigation and sign-out.

| run | sqlite | postgresql |
|---|---|---|
| regression test, without the fix (`without-fix.log`) | FAILED | FAILED |
| regression test, with the fix (`with-fix-regression.log`) | PASSED | PASSED |
| full UI suite (both files of the CI job), with the fix (`with-fix-full-ui-suite.log`) | 6 PASSED | 6 PASSED |

Local environment: Python 3.13.16, Playwright 1.66.0, chrome-headless-shell 160.0.8195.19, PostgreSQL 18.7.

**Limit:** the CI failure was observed once. Its link to this race is inferred from the failure point and
confirmed by forcing the ordering; the original CI timing was not reproduced. The sign-out branch is tested
together with the navigation branch, not with the navigation fix removed separately.
