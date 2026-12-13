# Contributing to UAO

Thank you for contributing. This project follows a strict *no-deletion,
evidence-first* policy.

## Ground rules

1. **Every change has a Work ID.** Use an existing ID from
   `roadmap/ROADMAP.active.csv` (e.g. `UAO-P06-101`). New work gets a new,
   never-reused ID added through `roadmap/active_changes.yaml`, then regenerate
   with `python3 tools/build_active_roadmap.py`. Search for duplicates first.
2. **No deletion.** Do not delete files, tests, docs, branches, tags, CI jobs,
   API routes, features, tables or data. Replace behaviour by adding the new
   path and keeping the old one as a documented legacy/deprecated path
   (see `GOVERNANCE.md` § Deprecation). Unsafe behaviour is disabled by an
   auditable setting, not by erasing it.
3. **No history rewriting.** No force-push, no `reset --hard` on shared work,
   no destructive `git clean`. `main` is protected; tags are immutable.
4. **Never commit secrets**, real endpoints, tokens or personal data. Use the
   placeholders in `.env.example` and `example.invalid` hostnames in fixtures.

## Branches, commits and pull requests

- Branch from `main`: `<area>/<short-topic>` (e.g. `dist/worker-leases`).
- Commit messages: Conventional Commits with the Work ID, e.g.
  `feat(dist): fenced partition leases [UAO-P06-101]`.
- Open a PR into `main` using the template. CI must be green; all review
  conversations must be resolved before merge.
- Each PR states: Work IDs, what changed, tests added, evidence produced
  (paths under `TEST_EVIDENCE/`), and what remains **untested**.
- Contributions are accepted under the Apache-2.0 licence (inbound = outbound).
  No DCO sign-off and no CLA are required.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python -m pytest            # full suite (SQLite)
UAO_TEST_PG_URL=postgresql://USER:PASSWORD@HOST:5432/postgres python -m pytest tests/distributed   # also on PostgreSQL (or pip install pgserver)
python3 tools/roadmap_audit.py roadmap/ROADMAP.csv
python3 tools/build_active_roadmap.py --check
```

## Evidence rule

Do not claim results you did not measure. Performance, availability and scale
numbers must come with the command, environment, version and raw output.
Gates that could not be executed are written as **untested**.
