# PR55: complete regression discovery on a disposable runner

This is a diagnostic laboratory on a separate orphan branch. It discovers all
test failures that can be reached within the workflow budget; it does not
replace PR55's official CI or make the PR ready for review.

The diagnostic candidate is
`ac6d7762be7271c7f04767cde6e701f6f541039c`, from the fork branch
`codex/pr55-regression-candidate-20261203`. It is **not the PR head**. At the
time this laboratory was prepared, PR55 remained at
`4f44b188ce58b6b7eb7b656071a9ccd33f2c90c0`, whose official `build-and-test`
failed. The candidate must match `reference/plan.json` and the complete source
manifests before execution; a placeholder or mismatched revision is rejected.

The baseline is upstream
`938c5b94d96d5541a7272b46de3edd31d417fa8d`. All candidate application/runtime
blobs must remain identical to PR55's
`81440b7842d1ba53ca8ec78bf1632109e5fb360f`. The only permitted changes since
that reference are these six test fixtures:

- `tests/test_bbs_ui_file_quota.py`
- `tests/test_file_upload_moderation.py`
- `tests/test_petscii_file_download.py`
- `tests/test_bbs_ui_terminal_upload_filename_sanitization.py`
- `tests/test_file_area_browse_lightbar.py`
- `tests/test_hub_generation_features.py`

Canonical Git object bytes are exported without checkout newline filters.
Every exported file is verified against its Git blob identity and SHA256
manifest: 2,584 baseline blobs and 2,593 candidate blobs. This laboratory must
not edit application source, weaken assertions, or mark failures as skips to
obtain a successful result.

## CI recipe and intentional diagnostic differences

The candidate's committed Docker recipe, build context, `.dockerignore`,
requirements and CI inputs are retained. The Python and Docker CLI base image
references are resolved to the immutable digests observed in official CI:

```text
python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25
```

Pinning these `FROM` references does not prove that the newly built image is
byte-identical to a past CI image: package downloads and build results are
recorded separately. No cached Maia application image or antivirus runtime is
used.

The batch membership follows the official recipe exactly, using GNU `ls` and
`split` inside the image:

```sh
cd /app
ls tests/*.py > /tmp/tfiles.txt
split -n l/15 -d /tmp/tfiles.txt /tmp/tbatch_
```

The seekable intermediate file is intentional. Do not pipe `ls` directly into
`split`, replace `tests/*.py` with `test_*.py`, sort the list differently, or
redistribute the files. There are 15 numbered batches, `00` through `14`.
Their complete file lists are part of the evidence.

Each batch uses the same pytest options as official CI except that **`-x` is
removed** and JUnit output is added:

```sh
python -m pytest $(cat /tmp/tbatch_XX) -vv -o faulthandler_timeout=120 \
  --junitxml=/evidence/batch-XX.xml
```

`XX` denotes the batch selected by the controller, not a literal input file.
Tests continue after an assertion failure, and subsequent batches are still
scheduled. A failure is retained, not converted into a passing workflow.

Every batch receives a fresh container. Tests run as root under `tini`, with
`FLASK_ENV=testing`, writable `/app` and a normal writable `/tmp` in the
container layer, matching the CI test environment. The committed
`deploy/sudoers.anetbbs` input is mounted read-only at
`/app/deploy/sudoers.anetbbs`. No host Docker socket, network interface other
than loopback, or published port is exposed. Source preparation and image
dependency downloads can use the runner network before the isolated tests.

This deliberately differs from the earlier private AV acceptance laboratory:
there is no `/out` mount and `/tmp` is not a separate tmpfs. Consequently, the
test that explicitly requires the special cross-filesystem laboratory layout
may skip. That skip is reported honestly; this diagnostic run does not claim
to repeat the previous cross-filesystem acceptance result.

## Capacity, deadlines and failure classification

Each batch has limits of one CPU, 3 GiB memory, a 3 GiB memory-plus-swap limit
(no additional container swap allowance), and 512 PIDs. Up to three containers
may run concurrently only when the memory preflight finds at least 12 GiB
total and 11 GiB available. Otherwise, concurrency is one and at least 4 GiB
must be available. Insufficient capacity fails the preflight rather than
starting a memory-heavy attempt. Capacity decisions and container settings
are recorded.

The GNU batch deadline is 15 minutes, with a forced kill 30 seconds after the
initial termination signal. A separate 1,050-second host watchdog bounds the
`docker wait` operation. It does not impose a separate hard deadline on each
`inspect`, log collection, kill or cleanup command. A stuck Docker daemon or
control operation can therefore leave collection partial until the global
workflow deadline. Cleanup targets only containers owned by this laboratory.

The controller has an internal **55-minute collection deadline**, reserving
five minutes before the **60-minute GitHub workflow limit** for cleanup and
artifact upload. This does not change the normal 15-batch traversal. At that
deadline, interrupted active batches are classified as
`GLOBAL_COLLECTION_DEADLINE_INTERRUPTED`; batches not yet started are
`NOT_STARTED_GLOBAL_COLLECTION_DEADLINE`. The report sets
`all_batches_completed=false`.

Neither budget guarantees completion of the worst-case sequential fallback:
all 15 batches could individually reach their deadlines. A deadline-limited
result is partial and any available evidence remains useful. No complete
suite or all-pass claim is allowed without terminal results for all 15
batches. Collection after a hard workflow cancellation or a stuck Docker
control operation may itself be partial.

The report distinguishes ordinary test failures, container OOM, batch/host
timeouts and infrastructure failures. When the kernel exposes them, cgroup
`memory.events`, `memory.peak` and `memory.max` snapshots before and after the
batch help identify a killed child even if Docker's `OOMKilled` field is
false; unavailable counters are recorded as such. It records pytest passed/skipped counts
separately from subtest counts. After all schedulable batches have been
attempted, any failure, missing batch or infrastructure error leaves the job
unsuccessful. Optional CI smoke results are separate from the 15-batch totals.
Even a complete diagnostic PASS is not a substitute for a successful official
CI run on the actual PR head.

## Reproduce on a disposable Linux Docker host

Use only a disposable machine with sufficient memory, GNU coreutils, Python,
Git and Docker. Run from this laboratory checkout. The static check must pass
before execution:

```sh
python scripts/check_static.py
harness="$PWD"
root="/var/tmp/pr55-full-audit-$(python -c 'import secrets; print(secrets.token_hex(4))')"
sudo python scripts/run_audit.py --root "$root" --harness "$harness"
sudo python scripts/collect.py --root "$root" --destination "$harness/artifacts"
```

Choose a new absolute scratch directory with the required eight-hex-digit
suffix for every attempt. Do not reuse a source tree, prior container or
existing database. If the run command reports test failures, still run the
collector; do not rerun or overwrite the failed attempt. GitHub's 60-minute
limit applies to the hosted workflow; standalone users must also arrange an
equivalent overall deadline if they want the same execution budget.

The collector exports only allowlisted text logs, JSON reports and JUnit XML
from the separate `/evidence` mount and setup evidence. It does not export the
container's application tree, raw test databases, private files or payloads.
Retain the complete batch lists, commands, exit classifications, image identity,
source manifests, capacity records and cleanup receipt alongside the results.

No SSH connection, shared Maia host, production account/database, live BBS,
external peer or `bbs.gks.es` participates. No antivirus engine/signature update
or real-AV acceptance trial is added by this diagnostic workflow. Transfers,
physical NAS behavior, production migration and power-loss recovery are not
certified by this regression sweep.
