# ADR-0004: Local execution isolation

- **Status:** accepted
- **Context:** UAO-DOC-05 §6 assumes imported code may be defective or hostile.
- **Decision:** the process and MCP connectors run child processes with a
  scratch working directory, a minimal environment (no inherited secrets), a
  hard timeout and no shell. HTTP connectors resolve credentials from named
  environment variables. Imported sources are copied to quarantine and inspected
  statically; nothing is executed during import.
- **Consequences:** this is process-level isolation, not a sandbox. High-risk
  capabilities should run in containers or microVMs; the connector boundary is
  where that stronger runtime would be plugged in.
