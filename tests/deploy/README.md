# Deploy tests

These tests run the scripts in `deploy/` as the servers run them. Each test file gets a
fresh Debian 13 container. The repository is read-only there, and only `test_release.py`
has the network.

## Run them

```sh
pnpm test:deploy
```

This builds the site, then runs every file but `test_release.py`. To run one file, or
one test:

```sh
sh tests/deploy/run.sh tests/deploy/test_update.py
sh tests/deploy/run.sh 'tests/deploy/test_update.py::test_a_bad_values_line_keeps_the_old_values'
```

`run.sh` needs only podman, and tests the `dist/` that is already built. After a change
in `src/`, run `pnpm build` first.

Two files need rootless podman, as they run in privileged containers:

- `test_systemd.py` boots systemd, so that each unit runs in its own sandbox. If systemd
  does not boot, the file is skipped, and the reason says what to fix. In CI it fails.
- `test_release.py` runs `release.py`, which builds the site in a podman of its own. It
  downloads pnpm, two build images and the site's packages, and takes about 5 minutes.
  Run it by name:

  ```sh
  sh tests/deploy/run.sh tests/deploy/test_release.py
  ```

  CI runs it each Monday, and on each pull request that changes a file listed in
  `.github/workflows/test-release.yml`.

`test_release_attestations.py` tests how `release.py` counts attestations. It needs no
network, so every run includes it.

## Read a failure

1. Read the test's name. It states the guarantee that broke, such as
   `test_a_bad_values_line_keeps_the_old_values`.
2. Find the command to look at:
   - If a script exits with a status the test does not expect, the failure shows its
     command, status and last 40 lines of output.
   - If a later check fails, "Captured stdout" shows each command that ran, with its
     status and full output. A failure about a systemd unit also shows the end of the
     unit's journal. A failure about `release.py` shows the end of its output, without
     the review.
3. Open the script that the command names. Its output usually names the check that
   refused, such as `values: a line doesn't match`.

## Add a test

- Put the test in the file for the script that it tests, such as `test_update.py` for
  `deploy/web/update.py`.
- Test one guarantee, and name the test after it.
- Take the setup from a fixture, and do not copy it into the test. `conftest.py` and
  `../conftest.py` have the shared ones. For example, `rendered` is a web server that
  has rendered the site once. A file can have its own, such as `monitored` in
  `test_monitor.py`.
- Put setup code that several test files share in `helpers/`.
- Change example data or a template only through `replaced()`. If the data changes
  later, the test then fails with a message about the data, not about the script.
- If the test needs a package that the image lacks, add it to
  `tests/deploy/Containerfile`.

Before you commit the test, prove that it can fail. Break the code that it guards, in a
copy, and check that the test fails with a clear message:

```sh
cp deploy/web/update.py /tmp/update.py   # then change the copy
podman run --rm --network=none -v "$PWD:/w:ro,z" \
  -v /tmp/update.py:/w/deploy/web/update.py:ro,z -w /w localhost/ccs-deploy-tests \
  python3 -B -m pytest tests/deploy/test_update.py
```
