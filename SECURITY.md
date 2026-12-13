# Security Policy

## Reporting a vulnerability

**Do not open a public issue for security problems.** Report privately through
GitHub Security Advisories: open the repository's **Security** tab and choose
**Report a vulnerability** (private vulnerability reporting is enabled).
Include affected version/commit, reproduction steps, impact and any proposed
fix. Do not include real credentials, production endpoints or personal data.

## Supported versions

| Version | Supported |
|---|---|
| `main` (unreleased 0.2.x development line) | Yes |
| 0.1.x (initial baseline commits) | Security fixes on a best-effort basis |
| Anything older / forks | No |

## Response targets

| Step | Target |
|---|---|
| Acknowledge report | 3 business days |
| Initial triage and severity (CVSS v3.1/v4) | 7 business days |
| Fix or mitigation for Critical/High | 30 days |
| Fix for Medium/Low | next planned release |
| Coordinated disclosure | after a fix is available, or 90 days, whichever comes first |

These are targets of a small open project, not contractual SLAs.

## Scope notes

- Secrets must never be committed. Secret scanning and push protection are
  enabled; Dependabot alerts and security updates are enabled.
- Imported capabilities, repository content, tool output and model output are
  treated as untrusted data (see `docs/05_GOVERNANCE_SECURITY_OPERATIONS.md`).

## OT / industrial safety disclaimer

UAO is **not** a PLC, Safety PLC, Safety Instrumented System (SIS) or a
deterministic real-time controller and must never be used as one. It does not
perform closed-loop control, interlock bypass, emergency commands or
autonomous machine start/stop. OT integration is read-only by default and any
write path requires a reviewed connector, an allowlist, simulation,
independent local interlocks and explicit approval by the site owner and the
safety officer under site procedures (see
`ARCHITECTURE_DECISIONS/0011-ot-safety-boundary.md`). Reports showing a way to
bypass these boundaries are treated as **Critical**.
