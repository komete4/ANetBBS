# Frozen PR55 migration and stock ClamAV laboratory

This orphan branch contains only the laboratory workflow, scripts, reference manifests, and documentation. It does not change application source or the PR55 branch. The workflow runs only on a push to `codex/lab-pr55-migration-clamav-20261203` in `komete4/ANetBBS`. It has a 30-minute job limit, read-only repository permissions, no secrets, no pull-request trigger, and no upstream workflows.

The application revisions are frozen:

| Source | Commit | Canonical Git blobs |
| --- | --- | --- |
| Existing upstream schema | `938c5b94d96d5541a7272b46de3edd31d417fa8d` | 2584 |
| PR55 candidate | `81440b7842d1ba53ca8ec78bf1632109e5fb360f` | 2593 |

`scripts/export_sources.py` fetches those public commits without credentials, reads every file directly with Git plumbing, validates its Git blob SHA1 and the frozen SHA256 manifest, and exports an exact file inventory. No checkout filters, line-ending conversion, application edits, or `.git` directory enter `/source`. Runtime guards revalidate the complete source and frozen laboratory scripts before and after every phase.

## Runtime and comparability

GitHub documents standard public `ubuntu-latest` jobs as fresh VMs with 16 GB RAM. This lab measures the runner instead of relying on the label: total RAM must be at least 6 GiB and available RAM must exceed 4 GiB before every phase. This gives more than 1 GiB of measured headroom beyond the **3 GiB** container cap. A runner that fails the guard aborts. The container has the same 3 GiB memory and swap limits, one CPU, 128 PIDs, a 128 MiB `/tmp`, UID/GID 1000, all capabilities dropped, no new privileges, a read-only root filesystem, no network interface except loopback, and no Docker socket. No host package installation, shared server, production data, or GKS service is used.

The image is newly built from immutable official Python 3.12 slim-bookworm, the previous 74-package Python freeze, and the exact candidate requirements. Debian supplies stock `clamav` and `clamav-freshclam`; image ID, package versions, binary hash, pip freeze/check, and build inputs are recorded. This image and the **3 GiB** resource cap differ from the earlier Maia environment. Application sources, four phase/observer scripts, scenario semantics, and absolute `/state` paths stay identical. No equivalence of image bytes, timing, or ClamAV database versions is claimed.

Preparation uses network access only to fetch public source, build the image, and run stock `freshclam` against `database.clamav.net`. The updater has only `SETGID` for its `initgroups` call. No custom signatures or bypasses are installed. `sigtool --info` must verify all three downloaded official CVD databases. Their exact hashes and versions are recorded; each application phase mounts them read-only with no network. Preparation failure is a failure, never an antivirus PASS.

## Sequential scenario

1. The actual base application creates a fresh synthetic SQLite database and legacy file-queue rows. It never uses `drop_all` after seeding.
2. The seed process must exit successfully. A separate process captures the stopped original schema, rows, foreign keys, indexes, files, and hashes.
3. The host copies the complete stopped state into a separate directory, preserving ownership and modes while proving all file inodes differ. Both directories are mounted, separately, at the same `/state` path; no absolute database path is rewritten.
4. The actual candidate offline migration CLI runs on the clone before any candidate application factory starts. The harness verifies the backup, unchanged non-queue schema and rows, queue relationships/uniqueness, existing files, and idempotence.
5. Candidate acceptance uses the real Flask application and routes through its WSGI `test_client`, `TestingConfig`/`TESTING=True`, and real login and CSRF. It starts no HTTP socket listener or background services. It checks existing downloads, a hot NAS listing cache, legacy private pending entries, and three ordinary user submissions. Real reviewer approval publishes a clean file once with the original author; a second approval does not duplicate or rescan it. EICAR and an unavailable scanner remain private and pending.

The unchanged observer invokes stock `/usr/bin/clamscan` with the original arguments and preserves stdout, stderr, and exit status. It records exactly two direct probes and two approval scans. EICAR is decoded only inside isolated `/state` and is never executed or exported. The scanner override is 180 seconds; the acceptance phase limit is **1100 seconds** to allow four serial scans and application work. The observer has no separate deadline or signal forwarding; the existing subprocess deadlines and outer container cleanup bound its lifetime. There are no concurrent complete scans. The 30-minute workflow deadline remains the overall limit, including preparation.

The original state is never mounted into a candidate phase and must remain byte-for-byte, ownership-, mode-, and inode-identical after all clone phases.

## Evidence and interpretation

The artifact collector walks only setup evidence and the phase `/out` directories. It permits JSON/JSONL/log/text files, validates UTF-8, rejects SQLite binary headers and raw EICAR content, and excludes private directories. It never exports `/state`, SQLite/backup files, quarantined uploads, sample payloads, application source, signatures, or the execution tar file. Synthetic SQL row/schema snapshots and hashes are evidence, not SQLite binary exports. Failed or timed-out phases retain logs, inspect metadata, and a failure receipt. Cleanup targets only containers carrying this scratch's unique ownership label.

The workflow is a laboratory result for the exact revisions above. A laboratory PASS does not repair or override PR55's existing CI failure, and it does not authorize marking PR55 ready. PR55 remains a draft while its CI condition is unmet. This lab does not claim production readiness, scanner throughput, transport coverage, or production schema migration.

## Local static validation

Run `python scripts/check_static.py`. A source export can also be validated against a local object store without running the application or scanner:

```text
python scripts/export_sources.py --root NEW_EMPTY_SCRATCH --harness . --local-repository PATH_TO_LOCAL_REPOSITORY
```

## Reproduce on a disposable Linux host

Use a Linux machine with Docker, Git, Python 3, sudo, at least 6 GiB total memory, more than 4 GiB available memory, and sufficient disk space. These commands create a new owned scratch directory and run the complete laboratory sequentially. Do not use a production host.

```bash
git clone --single-branch --branch codex/lab-pr55-migration-clamav-20261203 https://github.com/komete4/ANetBBS.git pr55-lab
cd pr55-lab
python3 scripts/check_static.py
LAB_ROOT="/var/tmp/gks-pr55-av-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
sudo -n python3 scripts/prepare.py --root "$LAB_ROOT" --harness "$PWD"
sudo -n python3 "$LAB_ROOT/lab/controller.py" "$LAB_ROOT" "$LAB_ROOT/lab/execution-plan.json"
sudo -n python3 scripts/collect.py --root "$LAB_ROOT" --destination "$PWD/artifacts"
```

If preparation or a phase fails, still run the final collection command to preserve evidence and clean up this scratch's owned containers. Each attempt requires a new scratch path. Alternatively, pushing this lab branch to its exact name in the fork triggers the same sequence on GitHub Actions. The four frozen scripts remain byte-identical to their original delivery. Their hashes are in `reference/frozen-scripts.json`.

## Verified platform references

- [GitHub-hosted runner resources](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
- [Workflow permissions and branch filters](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
- [Checkout v4.2.2](https://github.com/actions/checkout/tree/11bd71901bbe5b1630ceea73d27597364c9af683)
- [Upload-artifact v4.6.2](https://github.com/actions/upload-artifact/tree/ea165f8d65b6e75b540449e92b4886f43607fa02)
- [Official ClamAV database updating](https://docs.clamav.net/manual/Usage/SignatureManagement.html)

At preparation time the fork was public, Actions was enabled, all actions were allowed, and SHA pinning was not required. The workflow nevertheless pins its checkout and artifact actions to full verified commit SHAs.
