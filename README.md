# PR55 final quota and moderation validation

This separate orphan lab branch contains no application code or inherited upstream workflows. Only a push to `codex/lab-pr55-terminal-quota-final-20261203` in `komete4/ANetBBS` starts its single read-only-permission Actions workflow. It uses a fresh `ubuntu-latest` runner, a 30-minute job limit, full verified action commit pins, no secrets, no PR trigger, and no package publishing. It does not change the official PR build-and-test workflow.

The prior sealed laboratory run remains attributed to application `4f44b188ce58b6b7eb7b656071a9ccd33f2c90c0` and harness `9e2600646a6ad2a836c908a3fdb74fa4872bddcf`: 43 focal cases plus 2 subtests and 64 moderation cases. The consolidated run is separate; it does not relabel that earlier result.

## Exact source and scope

| Source | Commit | Canonical blobs |
| --- | --- | --- |
| Original main application control | `938c5b94d96d5541a7272b46de3edd31d417fa8d` | 2584 |
| Consolidated PR55 candidate | `def79d2660baa10080723e5216898945ec4d713a` | 2593 |
| Prior tested application identity | `81440b7842d1ba53ca8ec78bf1632109e5fb360f` | 2593 |

Every exported source file is verified against its Git blob SHA1 and canonical SHA256 manifest. The final candidate must differ from `81440b7` in exactly eight test files: `tests/test_bbs_ui_file_quota.py`, `tests/test_petscii_file_download.py`, `tests/test_file_upload_moderation.py`, `tests/test_bbs_ui_terminal_upload_filename_sanitization.py`, `tests/test_file_area_browse_lightbar.py`, `tests/test_hub_generation_features.py`, `tests/test_terminal_upload_area_storage_path.py`, and `tests/test_web_file_download_activity_correlation.py`. Every other tracked blob, including all application code, configuration, migration/scanner modules, package recipe, and official CI workflow, must remain identical. Static checks and runtime guards both enforce this. A missing or placeholder final SHA fails before any build.

This workflow runs focused unit and route regressions. It performs no new stock-antivirus integration or complete legacy-database migration trial; those are separate exact-`81440b7` evidence for the unchanged application. The selected migration/scanner unit tests still execute their own synthetic fixtures. A focused PASS here does not claim the official full build-and-test job has passed or authorize marking the PR ready.

## Official CI recipe and runtime

Both application images use their unmodified official `docker/Dockerfile`, `.dockerignore`, `setup.py`, requirements, editable package installation, and `linux/amd64` build. [Buildx named contexts](https://docs.docker.com/build/concepts/context/#example-pin-or-override-images) lock the original CI resolutions without changing the Dockerfile:

- `python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`
- `docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25`

The original tini entrypoint, default root user/capabilities, writable ephemeral image layer, `/app` working directory, `FLASK_ENV=testing`, and corresponding checkout sudoers template mounted read-only match CI. No app or test source-path override enters pytest. Each selected file runs in a fresh container and native pytest subprocess with `-x -vv -o faulthandler_timeout=120` and JUnit output. Only the explicit main test overlay described below differs in source. No host source is mounted writable.

Isolation differences are recorded: containers use `--network none`, no ports or Docker socket, `/tmp` is a 256 MiB tmpfs, and `/out` is a newly owned writable host directory on another filesystem. Actual device IDs and writability must be proved before tests. This makes the cross-filesystem moderation test run rather than skip. Runtime output at `/out` is separate from `/evidence`, which contains only logs, metadata, source/test hashes, and JUnit. The host collector never traverses `/out`'s host directory, including after a crash.

The runner measures at least 6 GiB total and more than 4 GiB available memory before each build/run. Test containers otherwise retain CI defaults; each phase has a 300-second external limit. Package versions, complete pip freeze, dpkg versions, editable metadata, Python version, and imported source paths are captured. Current main/candidate runtime metadata must match, and all 70 identifiable original-CI pip-install versions plus Python 3.12.16 are checked. Complete historical apt/pip build-tool snapshots were not retained, so no broader historical environment reconstruction is claimed. No host package installation, shared Maia host, production service, or SSH is used.

## Selected tests

The locked selection is in `reference/plan.json`.

The final candidate runs each of these focal files independently: terminal quota, PETSCII download, quota helper, file-area browse lightbar, file-areas lightbar, terminal upload filename sanitization, hub generation/upload routing, terminal area storage paths, and web download activity correlation. This covers the corrected positive fixtures, false-return and exception transfers, successful batch accounting, blocked transfers, and surrounding ANSI selection behavior, and the genuine CLEAN/valid-ZIP filename-sanitization fixture. The lightbar session fixture supplies its existing seeded user's ID so the real actor lookup runs; no authorization helper or application guard is replaced.

The original main application receives **only** the final `tests/test_bbs_ui_file_quota.py` as a read-only file overlay. Its three selected methods are `test_terminal_download_blocked_over_quota`, `test_terminal_failed_download_does_not_consume_quota`, and `test_batch_counts_only_completed_files_and_stops_over_quota`. They check zero consumption after failure/exception, existing attempt logging semantics, and consumption of only completed batch bytes. The positive test that requires a private snapshot is excluded. Both original and overlaid test hashes, exact selected nodes, unchanged main application hashes, mount inspect, and outcome scope are recorded. This result is called a **main application with final quota-test overlay control**, never an untouched-main-fixture result.

The final candidate also runs moderation policy, queue schema migration, scanner-result publication, FTP publication gating, smart-upload moderation queue, moderation configuration wiring, and upload size/rate-limit files independently. Actual JUnit cases and native subtests determine counts; no fixed total is assumed. The pending private-payload **single** and **batch** cases and the cross-filesystem approval/rollback case must appear explicitly and pass. Every selected phase must have zero failures, errors, and skips.

Tests own their existing mocks and synthetic fixtures; the runner introduces no scanner mock, replacement app function, fake ACK, or database patch. These unit suites are not presented as a real stock-ClamAV scan.

## Evidence and reproduction

All host canonical source files and every tracked file included in the Docker image are verified before/after, with `.dockerignore` omissions listed. The only permitted image-source exception is the precisely hashed main quota-test overlay. Each owned container is stopped, inspected, logged, and removed. An `always()` collector removes only this scratch's uniquely labelled containers and exports only validated UTF-8 JSON/JSONL/log/text/JUnit files. SQLite binaries, backups, runtime-output, private payload files, complete source trees, image layers, and production data are excluded.

```bash
git clone --single-branch --branch codex/lab-pr55-terminal-quota-final-20261203 https://github.com/komete4/ANetBBS.git pr55-final-lab
cd pr55-final-lab
python3 scripts/check_static.py
LAB_ROOT="/var/tmp/pr55-quota-final-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
sudo -n python3 scripts/run_validation.py --root "$LAB_ROOT" --harness "$PWD"
sudo -n python3 scripts/collect.py --root "$LAB_ROOT" --destination "$PWD/artifacts"
```

Run collection even if a build or test fails. Every attempt requires a new scratch path. Inspect the final validation receipt together with the separate official PR CI result.
