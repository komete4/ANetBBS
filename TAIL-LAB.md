# Public GKS tail regression diagnostic

This separate fork-only laboratory pins candidate
`17d06777bd1ab50bb1eb3a102d56a715fbfa0076` and main control
`5d932efcbed89fa57fa42ce440afe12f3e633b41`. Preparation has no runtime result. Prior c0 run48187930353 completed with four product test failures in translator-shadowed Tagline/TicFile loops; that sealed diagnostic is retained, and its passing nodes do not validate this new source.
It is a diagnostic subset, not the official full CI and not private-volume,
ClamAV, production or deployment acceptance.

The runner exports both full public Git trees with SHA-1/SHA-256 and executable
modes, guards bytes/modes before and after the build, and builds the committed
Dockerfiles unchanged. No target is selected, matching the official CI default
(candidate `standard`, main `runtime`). Only external Buildx contexts are pinned
to the already observed official Python/Docker image digests. Source/test
fixtures are not rewritten or overlaid. The excluded sudoers template is mounted
read-only exactly as in official CI. No data/.env/configuration/secrets are input.

Every candidate `tests/test_[r-z]*.py` runs, partitioned by initial letter in a
fresh container/pytest process. There is no `-x` or maxfail. A failing pytest
group is recorded and the remaining groups continue. Main separately runs the
original rlogin structural class as a compatibility control; those counts are
never added to candidate totals. Raw JUnit and subtest details are retained.

The default image user/root, tini, writable disposable `/app` layer, normal
capabilities and `FLASK_ENV=testing` match official CI. Explicit bounds are
network none,3GiB RAM/swap,2 CPUs,512 PIDs and600s per pytest process (660s outer
phase timeout). `/tmp` stays the image's writable executable filesystem, as CI
requires for restore wrapper shims. There is no container Docker socket, host
runtime data or application source bind mount. Only `/lab`RO, the official
sudoers RO and fixed `/evidence`RW are mounted. Containers are sequential to
avoid competing with the runner's memory headroom. The host checks4GiB available
memory and16GiB disk before building. Before admitting another group, the
internal30min budget must still contain the full660s phase allowance and90s
cleanup/collection reserve; otherwise the run stops as partial. The outer35min
workflow deadline is a final guard, never a successful-test claim.

Source snapshots before/after each test group, actual package maps, image
metadata, isolation/exit/OOM state, exact selections and stdout/JUnit expose
remaining failures together. Only fixed JSON/XML/log paths under the evidence
mount are collected. SQLite binaries and non-UTF8/oversized files are rejected;
log/XML synthetic secret assignments and the inert AV test string are redacted
in memory before export. Runtime DBs, fixtures, application data and other
container files are never walked or copied. Only exact label/name-owned
containers and unique temporary image tags are removed. Cleanup/timeout is not
test success. The workflow fails for test failures or incomplete infrastructure.

Windows preparation: `python -B lab_tail/check_static.py --root .`, pyflakes,
YAML parsing and diff check. Do not execute Docker/application/tests locally.
Root must review before commit/push and before the fork-only run is triggered.
