# DockerSentinel Multi-Host Monitoring and Recovery Design

## Status and evidence labels

This document describes the target architecture. The [project handoff](CURRENT_PROJECT_CONTEXT.md)
tracks implementation and live results. As of 28 December 2026 the CLI supports
registration, host-specific storage and concurrent SSH event streams. Sections
below describing the original single-host implementation refer to the baseline.

## Implemented GUI monitoring and recovery

The browser uses the loopback API on laptop A. Each selected registration maps
to an SSH socket forward to Docker on the destination. GUI sessions monitor
events, check failed starts periodically and record host-specific diagnoses.
Manual restart and opt-in automatic restart use the Docker SDK directly.
The server verifies the engine, container identity and state before starting
an exited container and verifies the outcome. SSH CLI watching stays read-only.
See [the GUI guide](docs/GUI.md#remote-recovery) for the policy and live demos.
Broader playbook changes and network dashboard access remain proposals.

## 1. Feasibility and technical challenges

Multi-host monitoring is practical if delivered incrementally. The current code already separates collection, diagnosis, recovery, persistence, API, and UI, and injects Docker factories in tests. These are useful seams. The major change is lifecycle and identity: `Watcher` currently owns one local Docker client/API client and starts one set of monitoring threads. Multi-host operation needs per-host clients, loops, error state, isolation, and host-aware persistence throughout diagnosis and recovery.

Important challenges include SSH tunnel lifecycle and host-key verification; Docker API compatibility and permissions; bounded retries without thread leaks; avoiding one offline host blocking others; globally unique ticket/container identity; schema migration; and authorization of high-impact Docker actions. Docker access is effectively root-equivalent on many Linux hosts. Running Ansible locally with `-i localhost, -c local` (verified in `sentinel/recovery/automation.py`) does not itself provide remote execution.

## 2. Existing and proposed architecture

**Existing (verified):** CLI and GUI use `Watcher`; it launches event, scanner, and memory threads around one `docker.from_env(timeout=120)` client. Collector/diagnosis/tracker build evidence and findings; `store.py` writes SQLite; `RecoveryManager` chooses recovery; `automation.py` invokes local Ansible playbooks. `ApiServer` uses `ThreadingHTTPServer`, binds `127.0.0.1`, and requires a random session token for API requests. The browser UI calls that API.

**Proposed:** add a host registry and supervisor. Each configured host gets an isolated `HostRuntime` with connection manager, Docker client, per-host watcher workers, status/backoff, and recovery policy. A shared coordinator routes events and API actions by immutable host ID. Existing collector, diagnosis, tracker, recovery rules, and playbooks should be reused where inputs are endpoint-agnostic; endpoint-specific operations should be injected rather than hidden in globals. SQLite remains central for a small single-user installation. The control center is a single point of failure and has no history ingestion while offline unless an agent is added later.

## 3. Requirements

**Functional (proposed):** add/edit/remove/test hosts; validate SSH identity and Docker reachability; list host status and containers; diagnose and retain host-scoped snapshots/tickets/actions/events; isolate host failures; alert once on offline and once on recovery; configure global and per-host monitor-only/recovery policy; route manual and automatic actions to the selected host; display connection and action outcomes. Reject duplicate/ambiguous host identities and prevent deletion from silently erasing history.

**Non-functional (proposed):** host failures must not stop other hosts; reconnect with capped exponential backoff and jitter; enforce connection, command, and shutdown timeouts; bound worker count and log volume; protect credentials and database files; make actions auditable and idempotent where possible; expose health and clear partial-failure state. Define supported host count and polling/event resource budgets before claiming scale.

## 4. Modules and change points

Add `sentinel/hosts/registry.py` (host records and validation), `connection.py` (SSH/tunnel lifecycle and host-key policy), `runtime.py` (one host’s clients/workers), and `supervisor.py` (start/stop, isolation, retry, state transitions). Add `sentinel/recovery/remote.py` for safe remote Ansible invocation and inventory construction. Keep secrets in a dedicated credential provider/interface, not host rows. Add migrations in `storage/store.py`, host-aware API routes in `interface/api.py`, CLI host commands, and host selection/status/components in `frontend/src/`. Adapt `Watcher` to accept an explicit host runtime/client and avoid process-global assumptions. Audit direct `docker.from_env()` calls across CLI, API, preflight, and repair paths so every selected host uses the same endpoint. Do not duplicate diagnosis rules per host.

## 5. SSH and remote Docker monitoring

The CLI uses OpenSSH Unix socket forwarding. Each worker creates a temporary
private socket and forwards it to `/var/run/docker.sock` on its registered machine.
The Docker SDK reads events through this socket. The SSH account needs Docker
socket access and the server must permit socket forwarding. The laptop demo
verified this path using loopback. Independent engines and reconnection remain
to be validated.

Use strict known-host verification (no automatic trust-on-first-use for unattended production), explicit identity files, restricted SSH options, keepalives, connect/read timeouts, and one tunnel per host. Never interpolate user-supplied host strings into shell commands; pass argument arrays and validate fields. Tunnel loss invalidates the endpoint and must close/recreate clients. Confirm event-stream behavior through forwarding and fall back to periodic scans if needed. “No extra software on remote host” is plausible only if Docker’s API is safely reachable and SSH/OpenSSH is present; remote Ansible modules may require Python and compatible Docker modules.

## 6. Remote Ansible recovery

**Verified:** existing playbooks run via a locally installed `ansible-playbook`, local inventory, and Docker modules. **Proposed:** generate a temporary inventory for the selected host and invoke Ansible with SSH transport, pinned host-key checking, the selected identity, connection timeout, and a strict allowlist of playbook names and variables. Prefer Ansible’s SSH transport over shelling out to arbitrary `ssh` command strings. Ensure playbooks target only the selected host and container; record host ID, action, attempt, result, and sanitized detail. Delete temporary inventory/vars securely and never log secret values. Gate all recovery with both global mode and per-host policy. Manual UI actions require authorization and confirmation; guessed source edits remain user-approved. Validate module/collection availability and privilege escalation explicitly. A network timeout after a mutating command has an uncertain outcome; report “outcome unknown” and inspect remote state before retrying.

## 7. Database and host data

Add versioned migrations (never edit released migration entries). Proposed `hosts` table: stable UUID, display name, address, SSH user/port, credential reference (not private key/password), enabled flag, recovery policy, timestamps. Proposed `host_state`: host ID, online/offline state, last success/error class, next retry, transition timestamp. Add non-null `host_id` to diagnoses, snapshots, actions, events, and host-related correction/image records; use foreign keys only if deletion/retention semantics are carefully defined. Replace uniqueness assumptions with host-scoped constraints, e.g. diagnosis `(host_id, container_id, finished_at, trigger)` and snapshot `(host_id, container_id)`. Include host in snapshot app-key lookup so identical app names on separate machines never share rollback history. Preserve old rows as a “local” host via migration/backfill, not nullable identity. Index host/time query patterns. Host deletion should disable/archive the record or explicitly preserve historical host identity.

SQLite is reasonable for a single control-center process and modest scale, but not a shared multi-user service with concurrent distributed writers. WAL does not make a database file safe on arbitrary network filesystems. If concurrent users/central deployments become a goal, consider a server database in a later architecture.

## 8. Authentication, authorization, HTTPS

**Existing:** API binds loopback and uses a random startup token checked on `/api` requests; this is suitable only for the local single-user design, not remote device access or multi-user roles. **Proposed:** do not simply bind the current server to `0.0.0.0`. Prefer a production reverse proxy terminating HTTPS and forwarding to a loopback-only app, or implement a reviewed TLS server. Add real user accounts, salted password hashing (Argon2id/scrypt via maintained library), session cookies with `HttpOnly`, `Secure`, `SameSite`, CSRF protection, expiration/revocation, rate limiting, and audit logs. Enforce role checks on every API route, not just UI visibility: viewer is read-only; operator can approved actions; admin manages hosts/users/policies. Use least privilege and per-host authorization. Protect against DNS rebinding/Host and Origin abuse. Do not store SSH private-key contents in SQLite or return secrets through API. For a student prototype, keep loopback-only and demonstrate remote access through a VPN; defer public multi-user access until auth/TLS is properly implemented.

## 9. Dashboard changes

Add a host overview with name/address, last-seen time, connection state, policy, and safe actions; host filters on containers, reports, events, and recovery history; host identity on every ticket/detail; clear stale-data indicators when offline; add/edit/test/disable host forms with credential references and key verification guidance. Keep “monitor only” conspicuous and show the effective policy before recovery. Do not render host/user-provided strings as HTML. Existing pages assume container names are enough to identify a container, so action URLs and client state must include host ID.

## 10. Cross-network connectivity

VPN (WireGuard/Tailscale) plus SSH is the recommended practical route: it gives the control center a routable private address and avoids public Docker exposure. VPN is external infrastructure, not a feature Sentinel installs; availability, ACLs, DNS, and key rotation remain operator responsibilities. Bastion/ProxyJump is a reasonable later enhancement if implemented using OpenSSH configuration safely. Direct internet SSH port forwarding is discouraged and cannot be made safe by changing the port. Reverse tunnels require a reachable control center, lifecycle supervision, and a different connection direction; defer them. VPN does not remove SSH host verification or authorization requirements.

## 11. Diagram specifications

Use these as report diagram briefs; they describe proposed design, not implemented behavior.

- **Class diagram:** `HostRegistry` owns `HostConfig`; `HostSupervisor` manages many `HostRuntime`; each runtime owns `SshTunnel`, `DockerEndpoint`, `Watcher`; watcher uses existing `Collector`, `Tracker`, `DiagnosisRules`, `RecoveryManager`, `Store`, and `Notifier`. `ApiServer` calls authorized host services. Show one-to-many host/runtime and host-scoped persistence.
- **Use-case diagram:** actors Admin, Operator, Viewer, Docker Host, and VPN/SSH infrastructure. Admin manages hosts/users/policies; operator monitors and requests permitted recovery; viewer reads status/reports; system detects failures, reconnects, diagnoses, records, and alerts.
- **Sequence diagram (failure/recovery):** remote Docker event or scan → host runtime → collector evidence → diagnosis/tracker → host-scoped store → policy check → remote Ansible → verify Docker state → action record/notification → API/dashboard update. Include offline/timeout branch with no blind retry of uncertain mutations.
- **Activity diagram:** host enabled? → establish verified SSH/tunnel → Docker ping → monitor event+scan loops → failure? → persist diagnosis → recovery permitted? → execute/verify or report only → reconnect/backoff on host failure → stop cleanly.
- **Data-flow diagram:** browser ↔ HTTPS proxy ↔ authenticated API ↔ supervisor/host runtimes ↔ SSH tunnel ↔ Docker API; API/runtime ↔ SQLite; runtime → notifier. Mark private key and session credentials as secrets, and redact logs/snapshot environment values.

## 12. Implementation methodology and phases

1. **Discovery/prototype:** pin supported OS/Python/Docker/Ansible versions; prove remote Docker SDK endpoint, event stream, tunnel teardown, and host-key policy with an isolated test host.
2. **Host model:** migration/backfill local host; CRUD, validation, credential references, connection test; no recovery yet.
3. **Read-only monitoring:** supervisor and per-host runtime; host-scoped snapshots/tickets/events; offline/recovery transitions; dashboard filters.
4. **Remote recovery:** inventory-based Ansible, per-host policy, action verification/audit, fault handling; keep default monitor-only until proven.
5. **Secure remote UI:** only after threat model; TLS termination, accounts, RBAC, CSRF/rate limits, audit and deployment documentation.
6. **Network modes and hardening:** VPN guide first; optional bastion; performance, migration, backup/restore, packaging, and supported-platform validation.

Each phase should have reviewable migration notes, docs, focused automated tests, and a rollback path. Do not combine schema, remote execution, and public-facing authentication in one release.

## 13. Proposed tests and expected outcomes

These are test plans, not results. Unit tests should use fake Docker clients and mocked SSH/Ansible processes: host validation rejects malformed/duplicate entries; host-scoped keys prevent same-name collision; one host exception leaves other runtimes alive; offline alert fires once per transition and recovery once; capped backoff resets after success; stop closes tunnels/threads; commands use argument arrays; host key mismatch refuses connection; timeout is bounded; viewer cannot invoke mutating endpoints; monitor-only produces no remote mutation; action routing targets only selected host; migration backfills legacy rows as local; pruning/backup preserve host identity; API escapes/validates user input. Integration tests on Linux with a disposable VM should verify ping, list/inspect/log/event stream, disconnect/reconnect, remote restart/pull/rollback against disposable workloads, Ansible failure and uncertain-timeout handling, and audit records. Browser tests should verify host filters and stale/offline indicators. VPN tests should confirm private routing without a public Docker port. Assert expected states and side effects; do not infer correctness from mocks alone.

## 14. Security, assumptions, and limitations

Questionable assumptions in the plain-language proposal: SSH key use does not automatically mean no credentials are saved (a key path/passphrase/agent reference is still configuration); SSH alone does not expose Docker API operations; local Ansible does not become remote without inventory/transport; Python on the host may not be sufficient for every collection/module; remote access is not inherently safe merely because it is a private network; and “exactly one” alert requires durable transition state and deduplication under restart/races. A control-center outage means no monitoring/recovery during outage in this centralized design. Offline status is based on timeout and cannot distinguish host power-off from network/SSH/Docker failure without separate probes.

Use dedicated SSH identities, restricted accounts/commands where feasible, strict host-key pinning, least-privilege Docker access, encrypted credential storage or OS key agent, owner-only DB/config permissions, redacted logs, API authorization on every mutation, audit trails, dependency pinning, and backups. Never expose Docker’s unauthenticated TCP API. A compromised controller/SSH key can control remote hosts; this is a high-impact trust boundary.

## 15. Windows and Linux compatibility

**Verified:** package metadata requires Python 3.9+ and classifies Linux; README documents a Windows data directory, and Python code includes Windows-aware path handling. The existing UI/API is standard Python HTTP server. This does not verify full Windows support. `notify-send` and documented Ansible setup are Linux-oriented; OpenSSH availability and key permissions differ on Windows; process/tunnel startup and termination, Unix socket Docker access, chmod semantics, and Ansible controller availability need platform-specific handling.

For an MCA implementation, make Linux the first supported control-center platform and test remote Linux hosts. On Windows, prefer WSL2 as the controller for the first prototype or explicitly validate native Windows OpenSSH, Docker Desktop endpoint behavior, and Ansible availability before claiming support. Remote Windows Docker hosts and Windows Ansible targets are separate scope and should be deferred. Document platform support as tested, partial, or unsupported rather than inferred.
