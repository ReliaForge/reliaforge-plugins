# Schema Runbook Examples

Self-contained `ui_mode: "schema"` Python runbook plugins with zero frontend build steps. Each plugin exposes typed Pydantic parameters with full EN/ZH labels and descriptions, RBAC minimum roles, single-use preview confirmation tokens, structured logs, and SSE streaming through `reliaforge.runbooks.create_runbook_router`.

## Included plugins

| Plugin | Action ID | Risk | Minimum role | Confirm | Purpose |
| --- | --- | --- | --- | --- | --- |
| `dns_cache_ops` | `dns.lookup_compare` | `safe` | `viewer` | No | Resolve `A`/`AAAA` records via the system resolver and compare against expected IPs with RTT latency |
| `dns_cache_ops` | `dns.multi_resolver_compare` | `safe` | `operator` | No | Run parallel UDP DNS wire queries across resolvers to detect propagation drift and inspect TTLs |
| `dns_cache_ops` | `dns.authoritative_latency` | `safe` | `operator` | No | Measure direct UDP/TCP DNS query RTT (`min`/`avg`/`max`), response flags (`AA`, `TC`, `RA`), RCODE, and answer count |
| `endpoint_triage` | `endpoint.http_probe` | `safe` | `viewer` | No | Probe HTTP reachability, trace redirect-chain hops, verify expected status, and audit security headers |
| `endpoint_triage` | `endpoint.tls_inspect` | `safe` | `viewer` | No | Perform live TLS handshake inspection for protocol, cipher, CA issuer, SAN DNS names, and expiry |
| `endpoint_triage` | `endpoint.tcp_latency` | `safe` | `operator` | No | Measure repeated async TCP connect RTT (`min`, `avg`, `p95`, `max`) and success rate |
| `backup_verify` | `backup.check_freshness` | `safe` | `viewer` | No | Check newest matching backup age and minimum byte size |
| `backup_verify` | `backup.verify_checksums` | `safe` | `operator` | No | Verify SHA-256 sums in `SHA256SUMS` inside `backup_dir` |
| `backup_verify` | `backup.checksum_audit` | `safe` | `operator` | No | Compute live SHA-256 checksums, sizes, ages, and freshness summary inside `backup_dir` |
| `backup_verify` | `backup.proxmox_sla_check` | `safe` | `viewer` | No | Audit live Proxmox `vzdump` backup SLA freshness via optional `proxmox.inventory` capability |

## Load the examples

Set `RELIAFORGE_PLUGIN_PATHS` to `examples/runbooks` before starting `reliaforge`:

```bash
export RELIAFORGE_PLUGIN_PATHS=./examples/runbooks
reliaforge
```

PowerShell:

```powershell
$env:RELIAFORGE_PLUGIN_PATHS = ".\examples\runbooks"
reliaforge
```

Each plugin declares an optional dependency on `ops_audit ^1.0.0`, and `backup_verify` also declares an optional dependency on `proxmox ^1.0.0`. When `ops_audit` is enabled in the same backend process, every executed runbook action automatically records an entry in `ops_audit`.

## Runbook HTTP and SSE endpoints

Replace `{plugin_id}` (`dns_cache_ops`, `endpoint_triage`, `backup_verify`) and `{action_id}`:

- `GET /api/v1/plugins/{plugin_id}/spec` — return localized runbook metadata, JSON Schemas for all action parameters, and recent runs.
- `POST /api/v1/plugins/{plugin_id}/actions/{action_id}/preview` — validate `{"params": {...}}`, enforce RBAC `minimum_role`, and return a single-use confirmation `token`, `target`, `summary`, `warnings`, and `expires_at`.
- `POST /api/v1/plugins/{plugin_id}/actions/{action_id}/execute` — consume `{"token": "..."}` once, execute the action, capture `ctx.log(...)` lines, record optional `ops_audit`, and return `run_id`, `audit_id`, `status`, `summary`, `logs`, and `result`.
- `GET /api/v1/plugins/{plugin_id}/runs/{run_id}` — fetch full details, logs, and JSON result for a run.
- `GET /api/v1/plugins/{plugin_id}/runs/{run_id}/stream` — stream live or replayed `event: log` frames followed by `event: done` over Server-Sent Events (SSE).

Example 2-step preview and execute flow:

```bash
curl --fail http://127.0.0.1:8000/api/v1/plugins/dns_cache_ops/spec

PREVIEW=$(curl --fail -X POST \
  http://127.0.0.1:8000/api/v1/plugins/dns_cache_ops/actions/dns.lookup_compare/preview \
  -H "Content-Type: application/json" \
  -d '{"params":{"hostname":"api.example.com","expected_ips":["198.51.100.10"],"record_type":"A"}}')

CONFIRM_BODY=$(python -c 'import json,sys; print(json.dumps({"token": json.load(sys.stdin)["token"]}))' <<< "$PREVIEW")

curl --fail -X POST \
  http://127.0.0.1:8000/api/v1/plugins/dns_cache_ops/actions/dns.lookup_compare/execute \
  -H "Content-Type: application/json" \
  -d "$CONFIRM_BODY"
```
