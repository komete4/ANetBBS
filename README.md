# PR58 native watchdog wait against current main

This separate laboratory follows Jerry's optional [PR54 watchdog comment](https://github.com/anetonline/ANetBBS/pull/54#issuecomment-7414606028) and validates application PR58 against current main. It is a normal child of the frozen, successful laboratory `90d6ac21ce6c1ee5f8c543af047afd4b37f08a52`. Previous laboratory branches and sealed attempts remain untouched. This is lab code, not application code; a lab PASS is not official CI approval.

The upstream baseline is `5d932efcbed89fa57fa42ce440afe12f3e633b41`. Its native watchdog and green monitor now poll every 250 ms before shutdown; the green monitor retains that upstream cadence in the candidate. The frozen candidate is `f93afe6167eec833ec8774285c694a5b95b2e5a1`. Complete manifests contain 2,617 blobs per tree; only the watchdog and its tests differ. The baseline is a functional control, not the historical WebSocket-hang control.

## Source and runtime

`scripts/freeze_candidate.py --repository PATH --candidate FULL_SHA` reads immutable local Git objects and locks both complete manifests after checking every blob SHA1/SHA256. It requires the candidate to descend from the baseline and limits its application diff to the watchdog and tests. Without a candidate it prepares only the upstream manifest. `check_static.py --allow-pending` is a preparation check never used by execution.

Runtime export uses exact commits through Git `ls-tree`/`cat-file`. Complete host source sets, included runtime-image tracked files, Docker-ignore omissions, laboratory scripts and cached browser assets are checked before/after phases. There is no app/test overlay.

Both official Dockerfiles are unmodified. Build contexts pin `python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` and `docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25`. A declared layer adds Chromium, Playwright 1.65.0 and wheel-hash-pinned py-spy 0.4.4 in `/opt/playwright`; application Python, packages and interpreter capability metadata remain separate. Runtimes/freezes/OS packages are observed, not claimed identical to historical images. Only the two browser containers add `SYS_PTRACE` for external read-only stack attribution; seccomp stays at its default, with no privileged mode or other added capabilities. Regression containers keep the official default capabilities.

## Native acceptance

Both modes run real `python deploy/serve.py`, production configuration, `TESTING=False`, synthetic login/CSRF and stock `base.html` Socket.IO. No app signal, clock, sleep, stop or exit replacement is used. Runtime networking is loopback only; cached assets include Socket.IO4.7.5 verified equal to its official npm distribution.

Before each process's first signal, external `py-spy dump --json` identifies the unique `watch` stack in `/app/anetbbs/web_shutdown.py` and its OS TID, accepting the observed qualified nested-function name. No locals or code injection are used. After the dump ends and a 100 ms settling interval, read `/proc/PID/task/TID/{status,stat,wchan,comm}` during a two-second quiet interval, without further stack sampling. Ambiguity fails rather than choosing an arbitrary futex thread. Upstream must show periodic voluntary context switches and nanosleep consistent with 250 ms polling: the permitted count is floor(elapsed/0.25)-1 through ceil(elapsed/0.25)+1, normally 7–10 around eight switches. Candidate must remain sleeping in futex with zero voluntary switches/CPU ticks. This is an observed interval, not a proof of all future workloads. The earlier attempts and their format failures stay in the separate 6 December delivery and do not count as results for these new sources.

The normal case holds a real 32MiB response with its native descriptor before EOF, then sends SIGTERM. Existing WebSocket close precedes release, without server namespace packet41. The admitted response finishes with exact bytes/SHA256 and autonomous rc0 within15.0s from before the syscall. New HTTP/polling return503 and native WebSocket admission fails. Restart has a new PID at the same host/port; the same tab reconnects with a fresh40 packet and unchanged identity/time origin/navigation count, without reload.

After another idle observation, hold a real 1 GiB sparse response unread after one byte. Actual SIGTERM must wake the attributed native TID into another wait. The process stays alive 10 s, then receives real SIGINT without resetting the observer anchor. A warning must report active HTTP and autonomous rc1 must occur within 15.0 s of the first signal. The observer fails if autonomous exit is not observed within the 15 s window and then cleans up its own process. An outer 180 s phase timeout is only a failure/cleanup guard, never success; the retained 20 s plan fields are not an active external watchdog. Forced exit interrupts unfinished work.

Eight fresh-container regression files cover watchdog/response lifetime, existing SMTP limits, Socket.IO access/revocation/CORS, entry-point redaction and docs. Actual JUnit ordinary/subtest counts are separate; selected failures/errors/skips fail. Official full CI is independent.

## Isolation and collection

Sequential containers retain known official root/tini/default capabilities and writable ephemeral `/app`, with network none, no published ports/socket, two CPUs,3GiB memory/swap and512PIDs. Lab/sudoers mounts are read-only; synthetic state and safe evidence are separate. `/tmp` explicitly requests `rw,nosuid,exec,size=256m`; actual kernel flags are recorded and checked. No SSH, host services, production data or `bbs.gks.es` participates.

Only fork pushes to `codex/lab-pr58-watchdog-20261208` trigger this read-permission workflow; no PR trigger/publishing. Every attempt has owned `/var/tmp/pr58-watchdog-current-main-8hex` scratch and the separate `pr58.watchdog.owner` label. Cleanup touches only that owner. The25min internal budget reserves collection within30min workflow time; partial evidence remains partial. The official PR CI runs independently; this laboratory runs the same eight focused regression files, not the full suite.

The collector walks safe setup/evidence only, excluding private DBs/profiles/credentials/payloads/source/Git. It validates UTF-8/JSON/XML and bounded PNG chunks. No detached jobs, Socket.IO application jobs, other servers, reverse proxies, TLS, physical NAS or production deployment are certified.

```bash
python3 scripts/check_static.py
LAB_ROOT="/var/tmp/pr58-watchdog-current-main-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
sudo -n python3 scripts/run_lab.py --root "$LAB_ROOT" --harness "$PWD"
# Always collect, including after failure.
sudo -n python3 scripts/collect.py --root "$LAB_ROOT" --destination "$PWD/artifacts"
```
