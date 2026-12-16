# ADR-0032: Observability scope and the monitoring identity

- Status: Accepted (2026-12-16)
- Work IDs: UAO-P08-004 (tenant isolation of aggregates), UAO-P08-101 (identity and authorisation slice).
- Extends: ADR-0010 (principals and roles), ADR-0025/0026 (site scope), ADR-0031 (admin console).
- Change record: CR-0005 (`roadmap/DEPENDENCY_CORRECTIONS.md`).

## Context
`GET /v1/metrics` and `GET /v1/cluster` accepted **any** authenticated principal. Both return
installation-wide data: the number of workflows, tasks and dispatch items of every tenant, the replicas,
the partition owners and the queue. A `viewer` of tenant `beta` could therefore read the workload of
tenant `acme`, and a site-restricted reader could count workflows of sites it cannot read. This breaks
tenant confidentiality (P08-004) even though no record content leaked.

Prometheus-style scrapers need a credential. The only credential that could read everything was the
platform `admin`, which can also create tenants, principals and change quotas. Giving a scraper that
token would be a large over-grant.

A second finding while fixing this: tenant reads (`list_workflows`, `list_approvals`, `list_nodes`,
`list_capabilities`) are gated by tenant membership and site scope, **not by role**. That is by design
(a `submitter` reads its own workflows), but it means that a new "read-only" role on tenant `*` would
inherit the right to list every tenant's workflows. A role check inside each read is not enough.

## Decision

### Two observability scopes
`ControlPlane.observability_scope(actor)`:
- requires one of `admin`, `operator`, `viewer`, `auditor`, `monitor`, otherwise 403
  (`submitter`, `approver`, `steward`, `node` get nothing);
- returns **platform** (installation-wide) only for a principal of tenant `*` **without** site
  restriction;
- otherwise returns **tenant scope**: the principal's tenant and its site labels.

`/v1/cluster` requires the platform scope (`require_platform_observer`), else 403. The tenant scope has
no cluster view: replicas, partitions and the shared queue are infrastructure of the whole installation.

`/v1/metrics`:
- platform scope: `uao_metrics_scope{scope="platform"} 1` followed by the existing global series;
- tenant scope: `uao_metrics_scope{scope="tenant",tenant="..."} 1` and only
  `uao_workflows`, `uao_tasks`, `uao_dispatch_items` counted over workflows of that tenant that the
  principal's site scope can read (`site_scope.workflow_clause`, fail-closed for site-less workflows
  under a restriction). Empty site set → no series. No replica, partition, outbox or lease series.

A tenant `admin` is still a tenant reader here: being admin of `acme` gives no installation-wide view.

### The `monitor` role and the monitoring identity policy
- New role `monitor`: read-only observability. It has no data reads and no writes.
- A principal whose roles are only `{"monitor"}` is refused (403) on every route except the allow-list
  `/v1/metrics`, `/v1/cluster`, `/v1/whoami`. The check runs in the shared authentication dependency on
  the **matched route template**, so path variants cannot slip past and routes added later are closed
  by default.
- A principal holding `monitor` together with other roles keeps exactly the reads of those other roles.
- Policy for scrapers: create a service principal on tenant `*` with roles `["monitor"]` and no site
  restriction:
  `uao dist --server http://cp-a:8080 --token-file admin.tok principal --tenant '*' --name prometheus --role monitor --out mon.tok`.
  Do not give a scraper an `admin` token. A tenant that wants its own dashboards uses a `monitor` or
  `viewer` principal of its tenant and gets the tenant scope.
- Creating a `*` principal requires the platform admin (unchanged, `create_principal`).

### Legacy `/metrics`
`src/uao/api.py` (`uao serve`) exposes `/metrics` with no authentication, like all its routes. That
server is the single-process, single-tenant legacy API, bound to `127.0.0.1` by default. It has no tenant
model, so it is not a cross-tenant leak. Its lack of authentication is the known P08-001 gap
(`UAO_AUTH_REQUIRED` not implemented, ADR-0010) and stays open there. Not changed here.

## Consequences
- Existing scrapers using a tenant token now see only their tenant; scrapers must move to a `*` monitor
  principal for installation-wide metrics. The runbook shows the command.
- The admin console shows "403 ..." in the Cluster card for tenant principals (already handled).
- Not addressed: `*` principals with non-admin roles still list every tenant in `list_workflows` and
  similar (intended "platform reader" model), while `get_workflow` of another tenant returns 404 for them
  (`can_access_tenant`). That inconsistency is recorded for P08-004 follow-up; it does not affect
  tenant principals.

## Tests
`tests/distributed/test_observability_scope.py` (SQLite and PostgreSQL):
`test_tenant_readers_get_only_their_tenant_and_no_infrastructure`,
`test_site_restricted_readers_count_only_readable_workflows`,
`test_installation_wide_view_needs_an_unrestricted_platform_principal`,
`test_monitor_role_grants_observability_only`,
`test_other_roles_and_anonymous_callers_are_refused`.
Browser: `test_admin_console_browser.py` checks a tenant viewer sees the Cluster card refused.
Mutation evidence: `TEST_EVIDENCE/p08-004/`.
