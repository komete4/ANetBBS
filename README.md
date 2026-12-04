# PR54 isolated shutdown review laboratory

This orphan branch contains only a laboratory harness, source manifests and cached public browser assets. Its one workflow runs only on pushes to `codex/lab-pr54-shutdown-review-20261204` in `komete4/ANetBBS`, with read-only repository permission, pinned checkout/upload actions, no secrets, no PR trigger and no publishing. It does not modify the application or the official PR CI workflow. A laboratory PASS does not imply official CI passed.

## Source and runtime

`reference/plan.json` locks the original PR54 baseline `286229c82b9f5c21111ab67f3b5c44ac4707ddaa` and the final reviewed candidate. A placeholder candidate fails before building. Complete source trees are fetched by exact SHA and exported through Git `ls-tree` and `cat-file`, verifying every Git blob SHA1 and canonical SHA256 against the manifests. Host source sets and all tracked files included in the runtime image are checked before and after each phase; Docker-ignore omissions are listed. No application or test overlay is permitted.

Both application images build from their own unmodified official `docker/Dockerfile`, requirements and editable package recipe. Buildx named contexts pin the image inputs without rewriting that Dockerfile:

- `python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`
- `docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25`

A separate lab layer adds Chromium and Playwright 1.65.0 in `/opt/playwright`. It does not install Playwright's greenlet dependency into the application's `/usr/local` Python environment. Native pytest and the real web server use application Python; only the browser driver uses the separate venv. Complete Python package/freezes, dpkg data and both interpreter identities are captured and compared between baseline and candidate. Browser system packages are a recorded laboratory addition, not an assertion of an identical historical CI OS image.

The runner requires at least 6 GiB total memory and more than 4 GiB available before every build/run. All phases are sequential. Each fresh container has network `none`, loopback only, no published ports or Docker socket, two CPUs, a 3 GiB memory/swap ceiling and 512 PIDs. It retains the official root user, tini entrypoint and writable ephemeral `/app` layer. `/lab` and the original sudoers test input are read-only; `/state` is private writable synthetic state, separate from safe `/evidence`. `/tmp` is a 256 MiB tmpfs. No host application source is mounted writable. No SSH, production service or production credential is used.

## Acceptance contracts

The driver starts the actual `deploy/serve.py` with the production factory and `TESTING=False`, without migration-only mode. Synthetic account/database/secret material and browser profiles stay under `/state`; they are not exported. The normal page loads its stock Socket.IO client; external public CDN assets are fulfilled from hash-verified cached bytes because runtime networking is disabled.

- **Baseline control:** a real open Socket.IO WebSocket remains open, an admitted HTTP payload completes with its exact SHA256, and new HTTP requests are refused after SIGTERM. Remaining alive through the 20-second observation is classified `EXPECTED_HANG`, followed by cleanup of that owned process. This reproduces the original defect; it is not a successful drain.
- **Candidate normal drain:** the same real-browser setup must receive the complete admitted HTTP payload, exit autonomously within 15.0 seconds of the first signal, and reconnect the same open page to a restarted server without reloading it. Wire evidence must show Socket.IO connection packet `40`, transport close and a new connection. Namespace-level disconnection does not satisfy this contract.
- **Candidate forced exit:** an outstanding real response must keep the process alive at 10 seconds. The actual warning marker and autonomous exit code 1 must occur within the full 15.0-second signal-to-exit budget. Transport closing and response cleanup are included. The source's native guardian starts forcing 100 ms before the deadline, allowing a bounded 10 ms warning opportunity. The external 20-second watchdog is only a failure/cleanup guard and can never make a candidate case pass.

Current markers are `Web drain started; total budget 15s from signal` and `Web drain deadline reached (15s total budget); forcing exit`. The driver records actual monotonic elapsed times and process exit codes. A forced exit is not described as successful draining, and a missing result remains incomplete.

Each file in `plan.regression_files` runs in a fresh container using native `/usr/local/bin/python -m pytest`, `FLASK_ENV=testing`, the untouched test fixture, and JUnit output. The selection covers HTTP/SMTP shutdown, Socket.IO access/CORS, existing SMTP hardening/functionality, mailbox quota and attachment boundaries, the real entry-point redaction helper and documentation category registration. Counts come from actual JUnit, including native subtests; no expected fixed total is substituted. Any selected failure, error or skip fails the lab.

This is HTTP response/accepted SMTP transaction shutdown coverage, not full-process quiescence. It does not certify detached jobs, Socket.IO application jobs, other protocol servers, reverse proxies, TLS, a deployment transition or SMTP forced deadlines.

## Safe evidence and reproduction

The Actions job has a 30-minute limit; the runner uses a 25-minute internal budget to reserve collection time. Every container carries the unique scratch ownership label. Normal and `always()` cleanup inspect that label before stopping/removing only those containers. Container caps, mounts, images, source guards, runtime metadata, JUnit and safe logs are retained. The collector walks only setup/evidence directories, never private runtime state, source trees, Git objects, profiles, DBs, payloads, raw HTTP bodies, HAR or traces. It accepts validated UTF-8 JSON/JSONL/log/XML and bounded PNG screenshots without embedded text metadata. It rejects SQLite/EICAR bytes, structured secret fields and authentication headers. Partial receipts remain partial.

```bash
git clone --single-branch --branch codex/lab-pr54-shutdown-review-20261204 https://github.com/komete4/ANetBBS.git pr54-lab
cd pr54-lab
python3 scripts/check_static.py
LAB_ROOT="/var/tmp/pr54-shutdown-review-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
sudo -n python3 scripts/run_lab.py --root "$LAB_ROOT" --harness "$PWD"
# Run this even if a build, acceptance case or regression fails.
sudo -n python3 scripts/collect.py --root "$LAB_ROOT" --destination "$PWD/artifacts"
```

Each attempt needs a new scratch path and an empty `artifacts` directory. Interpret the baseline receipt, candidate receipt, regression JUnit and collection receipt together; no PASS is claimed until all are available and independently reviewed.
