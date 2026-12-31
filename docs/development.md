# Development

Everything needed to work on coo_dataserver: the repo layout, building,
tests, CI and releases, and what's been tested. How it works inside is in
[implementation](implementation.md).

- [Repository layout](#repository-layout)
- [Building and running locally](#building-and-running-locally)
- [Tests](#tests)
- [CI](#ci)
- [Versions and releases](#versions-and-releases)
- [Conventions](#conventions)
- [Status](#status)
- [Open items](#open-items)

## Repository layout

| Path | What |
|---|---|
| `Containerfile` | server image (fedora-minimal + gitolite3 + git-annex + sshd) |
| `compose.yaml` | the services: gitolite, rclone (webdav), web (headers), optional Caddy for HTTPS |
| `compose.adopt.yaml` | override: show the server a folder of existing repositories, for `adopt-dataset` |
| `compose.build.yaml` | override: build the server image from this checkout instead of pulling it |
| `server/` | `entrypoint.sh`, `sshd_config`, the web-copy worker `annex-checkout` and its helper scripts, `adopt-dataset`, `Caddyfile` (HTTPS), `Caddyfile.web` (headers) |
| `gitolite/` | `gitolite.rc`, initial `gitolite.conf` and `roles.conf`; `local/` = gitolite `LOCAL_CODE` (commands, hooks, triggers); `patches/` = our changes to gitolite's own commands |
| `client/` | the `coo-tdata` Python package: `src/tdata/{core,cli,gui}.py`, unit tests in `client/tests/` |
| `tests/test_server.py` | integration test: real image, real compose file, two layers of users |
| `tests/test_annex_checkout.py` | the web-copy worker on its own: what it may change or delete |
| `tests/test_adopt_dataset.py` | `adopt-dataset` on its own: what it refuses, and that a refusal changes nothing |
| `tests/test_gitolite_local.py` | our gitolite triggers and `remove-user` on their own |
| `docs/` | user, admin, deployment, implementation and development docs |
| `.github/workflows/` | `tests.yml` (every push and PR), `release.yml` (`v*` tags) |

## Building and running locally

Server image, with the version from git:

```bash
podman build --build-arg VERSION=$(git describe --tags --always --dirty | sed 's/^v//') -t localhost/coo-dataserver:dev .
```

Run the stack from this checkout (builds the image as above):

```bash
mkdir -p data/www data/auth
ADMIN_KEY="$(cat ~/.ssh/id_ed25519.pub)" VERSION=$(git describe --tags --always) \
  podman-compose -f compose.yaml -f compose.build.yaml up -d --build
```

`data/` is in `.gitignore`. Use a scratch folder for real experiments, since
`data/` holds sshd host keys and repos that survive restarts.

Use `podman-compose`, not `podman compose`: the latter may hand off to
docker-compose, which needs the podman socket.

Client, editable:

```bash
pip install -e ./client          # needs the git tags for its version
python -m tdata --version
```

## Tests

Both layers use Python's built-in `unittest`; nothing to install.

**Client unit tests** (any OS, no server, no git-annex needed, under a
second). A fake runner records the git/git-annex/ssh commands instead of
running them:

```bash
python3 -m unittest discover -s client/tests -v
```

**Web-copy worker tests** (Linux with bash, perl, git and util-linux; seconds, no
containers or git-annex). The command below for the integration test runs
these too; on their own:

```bash
python3 -m unittest discover -s tests -p 'test_annex*' -v
```

**Tests of our gitolite additions** (the triggers and `remove-user`, with
stand-ins for gitolite; bash, perl and git), also part of the command below:

```bash
python3 -m unittest discover -s tests -p 'test_gitolite*' -v
```

**Tests of `adopt-dataset`** (with stand-ins for git-annex, gitolite and
rsync; bash, perl, git and util-linux), also part of the command below:

```bash
python3 -m unittest discover -s tests -p 'test_adopt*' -v
```

**Server integration test** (Linux with podman, podman-compose, git,
git-annex and ssh; about 2 minutes with a cached image):

```bash
python3 -m unittest discover -s tests -v
```

It builds `localhost/coo-dataserver:test` (with `VERSION` from
`git describe`), copies `compose.yaml` into a temporary folder with that
image, starts it with `--profile caddy` on free ports with throwaway keys,
runs the numbered checks in order as several users (admin, alice, bob,
carol), and removes everything. It skips itself where the tools are
missing.

| Variable | Effect |
|---|---|
| `COO_TEST_SKIP_BUILD=1` | reuse the last test image |
| `COO_TEST_KEEP=1` | leave containers and data in place for inspection |
| `COO_COMPOSE` | compose command to use (default: `podman-compose`) |
| `COO_SKIP_INTEGRATION=1` | skip the integration test entirely |

The GUI check (`test_18`) needs Xvfb and Tkinter and is skipped without
them.

## CI

[tests.yml](../.github/workflows/tests.yml) runs on every push to `main`,
every pull request, and as the first stage of a release:

- client unit tests on Ubuntu and Windows, Python 3.13 and 3.14, plus an
  install check (`tdata --version` must give a real version, not
  `0+unknown`);
- the integration test on Ubuntu 24.04 with podman.

A newer push to the same branch cancels the older run. **macOS isn't in
CI**: GitHub's hosted macOS runners (arm64 and Intel) repeatedly never
picked up jobs, and a release waits for every test job. Run the client
tests on a Mac by hand.

## Versions and releases

Versions come from git tags only; there is no version number in any file.

- **Client:** setuptools-scm (`client/pyproject.toml`, `root = ".."`).
  `v0.2.0` gives `0.2.0`; later commits give e.g. `0.2.1.dev3+g1a2b3c4`.
  Pre-release tags are converted to Python's form (`v0.1.0-alpha.1` →
  `0.1.0a1`). Without tags the version is `0+unknown` or a `dev` version.
- **Server image:** the `VERSION` build arg, used in the image label and
  the first log line. The release workflow passes the tag's version; local
  builds pass `git describe` or get `dev`.

To release:

```bash
git tag -a v0.2.0 -m "v0.2.0"
git push origin v0.2.0
```

[release.yml](../.github/workflows/release.yml) then runs the full test
workflow (at the tagged commit), and only if every job passes:

1. builds the server image for linux/amd64 and pushes it to
   `ghcr.io/coo-detectors/coo_dataserver` as `0.2.0`, `0.2` and `latest`;
2. saves that image (`docker save`, gzip) as
   `coo_dataserver-image-0.2.0.tar.gz` plus a `.sha256`;
3. creates a GitHub release with generated notes, and the image file,
   its checksum and the client wheel and sdist attached.

**Tag format:** semver, `vMAJOR.MINOR.PATCH`, with a hyphen for
pre-releases: `v0.2.0-alpha.1`, `v0.2.0-beta.1`, `v0.2.0-rc.1`. A
pre-release gets only its own image tag (never `latest` or `0.2`) and is
marked as a pre-release on GitHub. Don't use the Python spelling
(`v0.2.0a1`) as a tag: it isn't semver, so no image tags would be made.

If a release run fails, fix `main`, then either tag a new version or move
the tag (`git tag -f -a ...`, `git push --force origin refs/tags/TAG`) if
nothing was published under it.

The ghcr.io package is private: the COO-Detectors organization doesn't
allow public packages. Pulling it needs a login, so servers load the image
file attached to each release instead (release files download without a
login, since the repo is public).

## Conventions

- **Built-in features first.** Prefer gitolite's own commands, triggers
  and rules (and git-annex's) over custom code; our additions are small
  and live in `gitolite/local/`.
- **Client:** Python 3.13+, standard library only. Every user-visible
  operation is a sequence of git/git-annex/ssh commands in `core.py`, so
  the unit tests can check the exact commands. Keep the user guide's
  "Doing it with git and git-annex directly" section in step with `core.py`.
- **Rights are checked before anything changes** (client) and enforced by
  gitolite (server); never rely on the client for security.
- **Docs:** user-facing text goes in `docs/user-guide.md`, admin tasks in
  `docs/admin-guide.md`, installation in `docs/deployment.md`, internals in
  `docs/implementation.md`. The README stays short.
- New behaviour gets a client unit test and, if it touches the server, a
  numbered check in `tests/test_server.py`.

## Status

Tested end to end by `tests/test_server.py` (Fedora 45 image, rootless
podman with SELinux on, git-annex 10.20261208 on the client):

- server first start and restart on the same data; version label and log line;
- a first start cut off at several steps finishes on the next start; a bad
  admin key is refused; `ADMIN_KEY_FILE`; a changed `GIT_UID` keeps web
  passwords working;
- `ukm` adds users; FlatKeys rejects `team/carol`, `carol@lap.top`,
  `Carol_X`; non-admins can't run `ukm` or read `gitolite-admin`;
- `remove-user`: all of a user's keys (also unconfirmed `sskm` ones), roles and
  web password go; a user with a similar name is unaffected; unconfirmed keys
  can only run `sskm`;
- a dataset's special remotes aren't switched on in the server's repo, the web
  copy or a `tdata checkout`;
- names below another user's dataset or an HTTP-only folder are refused;
- `roles`: list for anyone, changes for admins only; `tdata create` refused
  until `roles add USER creators`; readers' `tdata update` refused before
  committing and raw `git push` denied; uploaders' updates reach other
  users' `pull`; `roles del` revokes;
- `tdata` create → list → checkout → update → pull between users; new
  datasets use `main`; checkouts are `annex.private` and untrusted (the
  server's `uuid.log` lists only the original and the server);
- a dataset pushed outside `tdata` with its data on `master` while the
  server's HEAD says `main`, and with underscores and capitals in its name:
  listed, checked out and served on the web;
- `pull` leaves local edits uncommitted and intact, also when it can't
  merge; `drop`/`get` in a subfolder; dropped files stay dropped on `pull`
  while new ones arrive; login failures show ssh's message;
- two users changing the same small file: the second is told how to combine
  them, nothing is sent and nobody else is held up, also when the clash was
  left by plain `git annex sync`; both versions of a big file are kept and
  listed; on an adjusted branch (as on Windows), `pull` after a clash brings
  everything in;
- web side: 401 without a login; `tdata web-password` stores bcrypt;
  listings and downloads work; `.git*` hidden; writes refused; HSTS (Caddy);
  the plain HTTP port bound to 127.0.0.1 only; new files visible within
  seconds, including after a bare `git annex copy --to` with no push;
- web pages get the isolating headers, on the port for a reverse proxy and
  through Caddy; PDFs don't; rclone isn't reachable around the `web` service;
- a deleted worker log is made again and belongs to `git`;
- the web-copy worker leaves alone plain folders that contain a git
  repository or share a name with an unshared dataset, and nested datasets;
- links in a dataset can't expose the web password file, system files or
  another dataset's `.git`; files committed unlocked are served;
- `tdata create` refuses a name that exists, continues after being cut off at
  several steps, and adds its rules to an existing `.gitattributes`;
- `tdata create` and `tdata update` refuse a folder with another git
  repository inside, unless it's ignored;
- a creator's mistyped checkout doesn't create a dataset;
- HTTP-only folders: clone/checkout/push get the HTTPS-only message;
  `tdata list` shows "web only", also with a git repository inside;
- content the web copy couldn't fetch is fetched by the next re-sync;
- `adopt-dataset`: an existing bare repository becomes a dataset (checkout,
  update, web copy, forced push denied) and the original is unchanged; one
  with a changed byte is refused and leaves nothing behind; the original's
  hooks path and web setting aren't taken over; a copy marked semitrusted
  afterwards stays so;
- GUI (Xvfb): Create/Update greyed with the reason for readers, on for
  owners; Create asks first, and Cancel changes nothing.
- `tdata checkout` prints the download size from git-annex's keys before
  downloading (asks only on a terminal or in the window);
- trust: the server untrusts the `tdata create` original and a hand-made
  clone on their first push; `checkout --full-copy daq1` stays semitrusted,
  is listed in the server's records, and reports new content after `pull`;
  readers can't make one;
- append-only: an owner's `git annex drop --from origin --force` fails and
  the content stays; a forced push is denied; `D` isn't available.

Not covered: the window's download question (the GUI check only reads
button states). Full copies are command-line only.

Tested by hand on **Windows 11** (Git for Windows, git-annex 10.20261026,
Python 3.13 in a conda environment): create, checkout, update, pull, get,
drop, web download; byte-identical files with `core.autocrlf=true`. The
GUI window itself wasn't confirmed visible.

Not tested: macOS clients, the DiskStation (Container Manager, DSM proxy),
real Let's Encrypt certificates, `docker compose` (tests use
podman-compose), filesystems without reflinks.

## Open items

- Deploy on the DiskStation and test there (see the deployment guide's
  "Not tested yet").
- Try `adopt-dataset` on the DiskStation: whether copies through the `/adopt`
  mount share disk blocks there, and `compose.adopt.yaml` itself, which the
  integration test doesn't use.
- Backups on the DiskStation (snapshots + Hyper Backup), and a documented
  restore.
- Re-enable sshd `PerSourcePenalties` where sshd sees real client addresses
  (needs an image setting).
- Confirm the GUI on Windows and the client on a Mac.
- User guide TODOs (contact, ports, Windows ssh-agent steps, host key
  fingerprint, naming convention, screenshot).
