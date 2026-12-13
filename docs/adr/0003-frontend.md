# ADR-0003: Zero-build dashboard served by the backend

- **Status:** accepted
- **Context:** UAO-DOC-02 FR-12 requires an administration interface. The
  package does not choose a frontend framework.
- **Decision:** ship a small vanilla ES-module dashboard (`src/uao/web/`) served
  by FastAPI. It calls the same REST API as the CLI.
- **Consequences:** no Node toolchain, no build step, one command to run. The
  dashboard is intentionally thin; richer UI work can replace it without
  touching the control plane.
