# GKS candidate on current ANetBBS

This branch is the GKS integration candidate, not an upstream contribution PR.
It starts at upstream `5d932efcbed89fa57fa42ce440afe12f3e633b41` (v1.1.99).
The production source reference remains
`81128981f243daf9e20aa667b400471a79f1b1c8`, equivalent in application/build
content to the frozen GKS runtime `45fcba8df40f2e38773a937362172a1d4ebc2ee6`.
The existing production image is not relabeled as this candidate.

## Integration boundaries

- Upstream already contains the common file intake/queue, SQLite upgrade and
  cache fixes, durable BinkP acknowledgement, poll outcomes and language menu
  improvements. Their old GKS implementations are not copied over them.
- Watchdog PR58 (`f93afe61`) and Unicode display PR59 (`57c19749`) are included
  once as separate cherry-picks while their upstream review continues.
- Strict ClamAV publication is an explicit GKS policy. The upstream optional
  scanner default remains unchanged. Use `.env.gks.example` with existing
  deployment configuration; the example contains no credentials.
- The Spanish catalog merges GKS entries with current upstream entries and
  preserves English defaults and SysOp overrides. Editorial wiki page bodies,
  settings, users, messages and mail are persistent data, not image content.
- Mail policy, quotas and storage use current upstream code. Preserve the
  pilot's existing configuration, volumes, relay, credentials and TLS mounts.
- GKS web explicitly disables password recovery, the browser terminal, ebooks,
  RSS, personal-page publishing and the external inter-BBS directory refresh.
  Preserve those environment opt-outs through both routes and worker startup;
  upstream defaults remain enabled. Personal-page serving is also disabled.
  The former separate-static-origin publishing mode is inactive in this
  production profile and is not introduced by this release.

## Shutdown

The optional `k4-web` image runs as UID/GID 1000, removes Python filecap and
opts into `ANETBBS_GRACEFUL_SHUTDOWN`. Upstream owns TERM/INT and the native
Event watchdog: 15 seconds total from the first web shutdown signal, including
transport closure. Repeated signals do not renew that deadline.

GKS accepted-work lineage and scheduler gates complement finite HTTP response
accounting. A clean web exit requires accepted children/workers to finish and
the final process-generation receipt to persist. Control tasks do not count
themselves as business work. Engine.IO closure preserves browser reconnection.
Manual web USR1/USR2 maintenance generations retain `GKS_DRAIN_TIMEOUT=60`;
this separate maintenance timeout does not extend the TERM deadline.

The current upstream NAS cache keeps reusable executor workers. GKS accounts
for each submitted job, its queued lifetime and accepted descendants, rather
than an idle worker's whole lifetime. Only confirmed concurrent-future
cancellation releases a queued job; cancelling an asyncio awaiter does not
release a running worker. Maintenance resume reuses the unchanged cache/pool.

SMTP uses upstream's current session/transaction/native-worker coordinator.
The new operating procedure waits for actual SMTP process exit and verifies
all SQLite writers have stopped; it does not rely on obsolete SMTP USR receipt
commands. Never replace SQLite while any writer remains alive.

Unknown/detached scheduler handlers deliberately prevent a clean receipt.
A timeout is not proof of completion. The native web watchdog remains armed
until actual exit; an expired deadline is a failed drain with a log warning.

## Build and rollout

Build `docker/Dockerfile --target k4-web` from the exact final Git revision.
The scanner release assets have fixed architecture-specific hashes. Signatures
and the existing GKS scan-lock wrapper remain external runtime mounts; secrets,
databases and files must never enter a build context or public CI artifact.
Pin the resulting image identity in Coolify, not `main` or `latest`.

Real-data upgrade/restore acceptance runs only in an isolated private lab.
Published build/test artifacts contain source and synthetic data only.
Production deployment, rollback execution and future activation of currently
disabled FTP/FREQ/Hatch/network features require their own operating decision.
The release receipt records exact image identities, tests, limits and cutover.
