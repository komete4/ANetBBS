# PR55 original terminal download fixture contrast

This orphan branch contains only a laboratory workflow, scripts, reference metadata, and complete source manifests. It does not change application code, tests, PR55, or the separate ClamAV laboratory. A push to exactly `codex/lab-pr55-terminal-quota-20261203` in `komete4/ANetBBS` starts one read-only-permission Actions workflow on a fresh `ubuntu-latest` runner. There are no PR triggers, secrets, package publishing, or inherited upstream workflows. The job limit is 30 minutes.

## Frozen controls

| Source | Exact commit | Canonical blobs |
| --- | --- | --- |
| Original main control | `938c5b94d96d5541a7272b46de3edd31d417fa8d` | 2584 |
| Failing PR55 head | `81440b7842d1ba53ca8ec78bf1632109e5fb360f` | 2593 |

The source exporter verifies every Git blob SHA1 and canonical SHA256 against the frozen complete manifests. It exports raw Git object bytes without checkout filters. Both sources must contain identical original quota/PETSCII fixtures, `conftest.py`, official Dockerfile, requirements, package metadata recipe, `.dockerignore`, sudoers template, and original CI workflow. Their hashes are recorded. No modified local worktree file enters either image.

## Same official CI environment

Two images are built with the **unchanged** `docker/Dockerfile` from each exact source. The build remains `linux/amd64`, loaded locally and never pushed. Buildx named contexts pin the Dockerfile's image references without editing the recipe:

| Official reference | Digest resolved in both original CI logs |
| --- | --- |
| `python:3.12-slim-trixie` | `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` |
| `docker:29-cli` | `sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25` |

The original editable package installation and `requirements-docker.txt` are used. No extra pip packages, test modifications, app patches, or alternate Python environments are installed. Tests run inside the images at `/app` with the original tini entrypoint, default root user/capabilities/writable layer, `FLASK_ENV=testing`, and the corresponding exported `deploy/sudoers.anetbbs` mounted read-only at `/app/deploy/sudoers.anetbbs`, as in CI. The host source is never mounted writable into a test container. It is revalidated completely before and after each build and run.

Each image must import its application modules from `/app/anetbbs`. Python, all installed distribution versions, complete pip freeze, dpkg versions, editable package metadata, and source paths are recorded and must match between the current control and candidate. The original CI logs show Python 3.12.16, pytest 9.2.0, pluggy 1.7.0, and 70 identifiable pip installation versions; all 70 and Python are checked too. A historical-version mismatch stops the workflow after preserving both plain executions.

The original CI did not retain a complete historical pip freeze or apt package snapshot. This laboratory therefore verifies the recorded 70 packages and exact current pair, and does not claim reconstruction of every historical build-tool or apt version. Fresh package resolution and build logs are retained. The immutable Python and Docker CLI base digests are the original CI resolutions.

Isolation changes are explicit: containers have `--network none`, no ports, no Docker socket, and only the lab scripts/read-only sudoers/evidence mounts. Test selection is focal and adds JUnit output. Root and the writable container layer match CI because the unchanged fixtures create SQLite files beside their test modules. This is safe only on the newly allocated runner and synthetic images. Runtime paths, test-created payloads, and SQLite files remain inside the discarded container layer. No production service, shared Maia host, or SSH is contacted. Measured memory must be at least 6 GiB total and more than 4 GiB available before every build/run; no additional per-container limits are imposed over CI defaults.

## Execution and meaning

The first pair runs the original `tests/test_bbs_ui_file_quota.py` with CI's `-x -vv -o faulthandler_timeout=120`, adding only JUnit output. Neither this run nor the PETSCII control changes `PYTHONPATH`, installs a report plugin, or replaces an application function. Expected results are **main: two PASS; candidate: the original positive case FAIL, send_file called zero times**.

The original PETSCII positive node `tests/test_petscii_file_download.py::PetsciiFileDownloadTests::test_downloading_a_real_file_calls_send_file_with_xmodem` then runs on both sources, again untouched and in fresh containers. It is expected to pass on main and fail on the candidate's new path admission.

Finally, fresh-container diagnostic quota repetitions add only a read-only pytest reporting hook from `/lab`. The original tests still own their existing transfer mocks. The hook introduces no new mocks and changes no arguments, return values, configuration, quota, or database rows. It reads the live app configuration, original failing frame locals, actual temporary file hash/size, quota/activity rows, catalog/area counts, and terminal transcript, then writes JSON under `/out`. Its reads use a SQLite read-only connection. The plain results remain separate evidence.

The candidate diagnostic must show the original 100-byte raw temporary file outside its configured upload root, no associated FileArea or published FileUpload for that path, and zero calls to the original fixture's `send_file` mock. Unrelated factory-seeded areas are recorded and preserved. The new public-path guard rejects the fixture before transfer. Successful reproduction is named `EXPECTED_MAIN_PASS_CANDIDATE_FAILURE_REPRODUCED`; it does **not** mean candidate CI passes or authorize marking PR55 ready. Any unexpected result, timeout, OOM, observer error, or dependency mismatch fails this workflow.

Every container gets its scratch's unique ownership label. Each run has a 300-second external limit, is stopped before inspection and cleanup, and records its final state. Canonical host source hashes and every tracked file included in the Docker image are verified before/after; `.dockerignore` omissions are listed explicitly. Evidence includes source/fixture hashes and public fixture source snapshots, actual diagnostic metadata, logs, JUnit, commands, image inspect, and environment comparisons. The collector walks only evidence directories, validates safe text extensions/UTF-8, and rejects SQLite binaries or raw EICAR data. It never exports SQLite files, temporary payloads, complete application trees, credentials, or container layers. Cleanup targets only the unique ownership label.

## Reproduce on a disposable Linux host

```bash
git clone --single-branch --branch codex/lab-pr55-terminal-quota-20261203 https://github.com/komete4/ANetBBS.git pr55-quota-lab
cd pr55-quota-lab
python3 scripts/check_static.py
LAB_ROOT="/var/tmp/pr55-quota-ci-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
sudo -n python3 scripts/run_contrast.py --root "$LAB_ROOT" --harness "$PWD"
sudo -n python3 scripts/collect.py --root "$LAB_ROOT" --destination "$PWD/artifacts"
```

Run collection even if the build/test command fails. Every attempt needs a new scratch directory. Actions performs the same cleanup under `always()`.

Docker documents [overriding an image with a named build context](https://docs.docker.com/build/concepts/context/#example-pin-or-override-images). The workflow uses full verified action commit pins for [checkout](https://github.com/actions/checkout/tree/11bd71901bbe5b1630ceea73d27597364c9af683) and [artifact upload](https://github.com/actions/upload-artifact/tree/ea165f8d65b6e75b540449e92b4886f43607fa02). Actions eligibility was verified on the public fork; only this exact lab branch can trigger this workflow.
