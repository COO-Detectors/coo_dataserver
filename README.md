# coo_dataserver

A small server for git-annex datasets (detector test data), plus a
simple client for people who don't know git-annex.

- **gitolite** handles ssh access and permissions.
- **git-annex** stores the large files.
- A **hook** keeps a plain checkout of every repo, with all content present,
  under `data/www/<repo>`. **rclone** serves that folder read-only over
  WebDAV and as browser pages, behind **Caddy** for HTTPS. Every web
  request needs a login.
- **`client/`** is the `coo-tdata` Python package (standard library only):
  the `tdata` command and a Tkinter window (`tdata-gui`) for create /
  checkout / pull / update.

```
client ──ssh──▶ gitolite ── hooks ──▶ data/www/<repo> ◀── rclone (WebDAV/HTTP) ◀── Caddy (HTTPS) ◀── browsers, drives
                 data/git/repositories/<repo>.git   (content shared via reflink/hard link)
```

## Layout

| Path | What |
|---|---|
| `Containerfile`, `compose.yaml` | server image (fedora-minimal) and the three services |
| `compose.build.yaml` | override to build the server image locally instead of pulling it |
| `.github/workflows/` | tests on every push; releases on `v*` tags |
| `server/` | entrypoint, sshd config, checkout worker (`annex-checkout`), Caddyfile |
| `gitolite/` | our gitolite additions: rc, initial conf, hooks, triggers, FlatKeys trigger |
| `client/` | `coo-tdata` Python package |

## Server

```bash
mkdir -p data/www data/auth
export ADMIN_KEY="$(cat ~/.ssh/id_ed25519.pub)"   # first start only
export WEB_URL=https://data.example.org:4443      # public web address
export IMAGE_TAG=0.1.0                            # release to run (default: latest)
docker compose up -d                              # or: podman compose up -d
```

- The server image is pulled from
  `ghcr.io/coo-detectors/coo_dataserver:IMAGE_TAG`, built by CI for each
  tagged release (linux/amd64). Pin `IMAGE_TAG` in production and change it
  on purpose to upgrade. To build from this checkout instead (development):
  `docker compose -f compose.yaml -f compose.build.yaml up -d --build`.

- ssh: port 2222 (`SSH_PORT`), for git, git-annex and the admin commands.
- Web: rclone serves plain HTTP on `127.0.0.1:8080` (`WEB_BIND`,
  `WEB_PORT`). Put a reverse proxy on the same host in front of it for
  HTTPS (see "Running on a Synology DiskStation"). Never publish that port
  beyond the host: logins would travel unencrypted.
- Or let the bundled **Caddy** do HTTPS: `mkdir -p data/caddy`, set
  `DOMAIN`, and add `--profile caddy` to every compose command. Caddy gets
  Let's Encrypt certificates itself, which only works if ports **80 and
  443** are reachable from the internet (on `HTTP_PORT`/`HTTPS_PORT`
  forwarded from 80/443). Let's Encrypt never checks other ports. Rootless
  podman can't bind ports below 1024 by default: allow it
  (`sysctl net.ipv4.ip_unprivileged_port_start=80`) or forward to high
  ports.
- Everything persistent is under `./data`: `git/` is the gitolite home,
  `www/` holds the served checkouts, `ssh/` holds the host keys, `auth/`
  holds the web passwords, `caddy/` holds Caddy's TLS certificates (if used).
  Repos and checkouts share one mount so the web copy can share disk
  blocks with the repo (reflink on btrfs/XFS, or hard link) instead of
  taking the space twice.
- Back up `data/git` and `data/auth`. You can always rebuild `data/www`,
  and Caddy can re-issue its certificates.

The image is based on `fedora-minimal` (release set by the `FEDORA_VERSION`
build arg, default 45). It uses Fedora's `gitolite3`, `git-annex`,
`openssh-server` and `tini` packages.

### Settings (compose `environment:`)

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_KEY` / `ADMIN_KEY_FILE` | | admin public key, used on first start |
| `ADMIN_NAME` | `admin` | gitolite name for that key |
| `WEB_URL` | `https://DOMAIN` | public web address (with port, if not 443), shown in the HTTP-only message |
| `WEB_BIND` / `WEB_PORT` | `127.0.0.1` / `8080` | where rclone's plain-HTTP port is published, for a reverse proxy on the same host |
| `SSH_PORT` | `2222` | published ssh port |
| `DOMAIN` | `localhost` | with `--profile caddy`: the public DNS name Caddy gets a certificate for (`localhost` = Caddy's local test CA) |
| `HTTP_PORT` / `HTTPS_PORT` | `80` / `443` | with `--profile caddy`: Caddy's published ports |
| `SHARE_DEFAULT` | `true` | publish repos on the web side unless the repo's config says otherwise |
| `RESYNC_INTERVAL` | `600` | seconds between checks for changes the hooks missed; 0 = off |
| `DROP_UNUSED_INTERVAL` | `86400` | seconds between removals of old content from each web copy; 0 = never |
| `GIT_UID` / `GIT_GID` | 1000 | match ownership of `./data` on the host |
| `GITOLITE_MANAGE_RC` | `1` | 0 = keep your own edits to `data/git/.gitolite.rc` |

### Access rules

On first start the server installs [gitolite/gitolite.conf](gitolite/gitolite.conf)
and [gitolite/roles.conf](gitolite/roles.conf):

- **Only `@creators` can create a dataset**, by pushing to a new name
  (`tdata create` does this). The creator owns it and can add
  collaborators: `ssh -p 2222 git@HOST perms NAME + WRITERS alice`.
- **`@uploaders` can push updates to every dataset**, as can each dataset's
  creator and its `WRITERS`.
- **Everyone else with a key can only read** (checkout and pull).
- **Only the admin can touch `gitolite-admin`.** The catch-all dataset rule
  also matches that name, so the config has an explicit deny rule for it.

Per-repo overrides need a line in that config, for example
`config httpshare.enabled = false` (never publish over HTTP) or
`config httpshare.branch = main` (publish that branch instead of HEAD).

Every web request needs a login (see "Web access" below), and every user
with a web password can read every published dataset, as over ssh. Set
`httpshare.enabled = false` on a repo to keep it off the web side entirely.

### Roles: who can create and upload

Two gitolite groups, kept in `conf/roles.conf` inside the admin repo. The
admin (`ADMIN_NAME`) starts in both. Manage them over ssh with the `roles`
command; it rewrites that file and runs `gitolite push`, like ukm does:

```bash
ssh -p 2222 git@HOST roles                          # list (anyone)
ssh -p 2222 git@HOST roles add alice creators       # admins only
ssh -p 2222 git@HOST roles add carol uploaders
ssh -p 2222 git@HOST roles del carol uploaders
```

Users don't need a key yet to be added (the command just notes it). Removing
a user from `creators` doesn't affect datasets they already own.

### Managing users and keys

Nobody needs to clone `gitolite-admin`. Keys are managed over ssh with
gitolite's own commands (examples use `ssh -p 2222 git@HOST`):

**Admins: `ukm`** (gitolite's user key manager)

```bash
cat alice.pub  | ssh -p 2222 git@HOST ukm add alice          # new user alice
cat laptop.pub | ssh -p 2222 git@HOST ukm add alice@laptop   # second key for alice
ssh -p 2222 git@HOST ukm list
ssh -p 2222 git@HOST ukm del alice@laptop
```

Adding a key under a new name creates that user. Removing their last key
locks them out. Anything they own on the server stays.

**Users: `sskm`** (self-service: their own extra keys only; an admin adds
the first key)

```bash
cat ~/.ssh/new.pub | ssh -p 2222 git@HOST sskm add @laptop   # sent with your existing key
ssh -p 2222 -i ~/.ssh/new git@HOST sskm confirm-add @laptop  # confirmed with the new key
ssh -p 2222 git@HOST sskm list
ssh -p 2222 git@HOST sskm del @laptop                        # then confirm-del from another key
```

**Key names are flat, and that's enforced.** Every key is
`keydir/USER.pub` or `keydir/USER@LABEL.pub`. There are no subfolders,
because gitolite documents sskm as working only with the flat layout.

- USER: lowercase letters, digits, `.` and `-`. LABEL: lowercase letters,
  digits and `-`. No `.` is allowed in a label, because gitolite would then
  read `alice@lap.top` as a user named `alice@lap.top`. No `_` is allowed,
  because gitolite rejects key files with that character.
- `ukm add` and `sskm` arguments are checked by a gitolite INPUT trigger
  ([FlatKeys.pm](gitolite/local/lib/Gitolite/Triggers/FlatKeys.pm)). It
  can't be done with access rules alone, because ukm and sskm commit with
  `gitolite push`, which skips them. `ukm del` is always allowed so a
  badly named key can be removed.
- Direct pushes to `gitolite-admin` are checked by a `VREF/NAME` rule in
  [gitolite.conf](gitolite/gitolite.conf).
- `ADMIN_NAME` follows the same USER rule.

As gitolite's docs warn: never force-push `gitolite-admin`, since ukm and
sskm commit to it too. If two key changes run at the same moment, one may
fail; run it again.

### Web access (HTTPS, WebDAV, browser)

The public address (`WEB_URL`) shows a browsable listing of every published dataset,
and the same address works as a read-only WebDAV drive: Windows "Map
network drive", macOS Finder "Connect to Server", Linux file managers
(`davs://NAME:PORT/`), or `rclone`.

- **HTTPS** comes from the reverse proxy in front (DSM on a DiskStation),
  or from the optional Caddy service, which also sends an HSTS header.
- **rclone** serves `data/www` read-only (`--read-only`, and the folder is
  mounted read-only). It follows the annex links (`--copy-links`) and hides
  `.git*` paths. New files show up within seconds.
- **Logins:** your web login is your gitolite user name. Each user sets
  their own password over ssh: `tdata web-password` (or the GUI's "Web
  password..." button) prompts without echo. The plain form,
  `ssh -p 2222 git@HOST htpasswd`, shows the password as you type.
  Passwords are stored with bcrypt in `data/auth/htpasswd`, which rclone
  re-reads whenever it changes. Users without a password have no web access.
- The `htpasswd` command is gitolite's own, copied at build time from the
  same release as ukm, with MD5 (`-m`) changed to bcrypt (`-B`). The build
  fails if upstream's line changes. It uses `htpasswd`'s default bcrypt cost
  (5). That's cheap to check on every WebDAV request, but less resistant to
  cracking if the file leaked.
- Whole-folder zip downloads are turned off (`--disable-zip`), since
  datasets can be very large. rclone is pinned to 1.76.1, the tested
  version; update the tag in `compose.yaml` deliberately.
- Windows Explorer's built-in WebDAV client has a registry file-size limit
  (`FileSizeLimitInBytes`), which may block large detector files. rclone,
  Cyberduck or WinSCP don't have that limit.

### Running on a Synology DiskStation

The DiskStation's Container Manager runs the compose file with Docker,
and DSM's built-in reverse proxy provides HTTPS with the NAS's own
certificate, on a port of your choice (e.g. 4443). Synology volumes are
btrfs, so the web copies share disk blocks with the repos (reflinks).

1. **Certificate:** in DSM, Control Panel > Security > Certificate, make
   sure there's a valid certificate for the public name (e.g.
   `coo-nas.caltech.edu`). DSM's own Let's Encrypt option needs port 80
   reachable from the internet too; otherwise import a certificate.
2. **Project:** copy this repo to a shared folder (e.g.
   `/volume1/docker/coo_dataserver`), create `data/www` and `data/auth`
   in it, and add a `.env` file next to `compose.yaml`:
   ```
   ADMIN_KEY=ssh-ed25519 AAAA... you@laptop
   WEB_URL=https://coo-nas.caltech.edu:4443
   SSH_PORT=2222
   ```
   and `IMAGE_TAG=0.1.0` (the release to run). In Container Manager >
   Project > Create, choose that folder and the existing `compose.yaml`;
   it pulls the images. (Or over ssh as an admin: `sudo docker compose up
   -d`.) To upgrade, change `IMAGE_TAG` and rebuild the project.
3. **Reverse proxy:** Control Panel > Login Portal > Advanced > Reverse
   Proxy > Create. Source: HTTPS, host `coo-nas.caltech.edu`, port 4443,
   with HSTS enabled. Destination: HTTP, `localhost`, port 8080. Then in
   the certificate settings, assign the certificate to this entry.
4. **Firewall and router:** open 4443 (web) and the ssh port (2222) to the
   outside, and nothing else from this project. rclone's port 8080 stays
   on the NAS's loopback.
5. Users set `tdata config server ssh://git@coo-nas.caltech.edu:2222`.

Not tested on a DiskStation yet: Container Manager's Docker version,
ownership of `./data` (rootful Docker; set `GIT_UID`/`GIT_GID` if files
should belong to a NAS user), and whether DSM's proxy needs larger
timeouts for very large downloads.

### HTTP-only folders (plain data, not datasets)

Any folder in `data/www` without a `.git` inside is served like a dataset
(same HTTPS address, same logins), but it isn't a git-annex dataset. Copy
data in on the server, for example
`rsync -a run-photos/ server:/path/to/data/www/run-photos/`. The checkout
worker never touches folders without `.git`.

- **Clone or push attempts get a clear message.** A gitolite trigger
  ([HttpOnly.pm](gitolite/local/lib/Gitolite/Triggers/HttpOnly.pm)) stops
  `git clone`, `git push`, `tdata checkout` and git-annex on such a name with
  `'NAME' is served over HTTPS only ... https://DOMAIN/NAME/`. It also keeps
  anyone from creating a dataset with the same name.
- **`tdata list`** shows them as "web only", with their address. It gets
  them from the `web-only` gitolite command (`ssh git@HOST web-only`).
- The address in the message is `https://DOMAIN`. Set `WEB_URL` on the
  gitolite service if the public address differs (e.g. a non-standard port).
- A top-level folder that only groups datasets (e.g. `group/` holding
  `group/run1`) isn't listed as web-only. Cloning the bare `group` name
  still gets the HTTPS-only message.

### How the checkout stays current

- `post-receive`, which runs on every push, and `post-update-annex`, which
  git-annex runs when it records new content, both queue a background
  refresh. Pushes don't wait for it.
- **Every 10 minutes** (`RESYNC_INTERVAL`), the server checks all repos and
  refreshes the ones that changed since their last refresh. This catches
  content uploaded with a bare `git annex copy --to`, which no push hook
  sees. "Changed" means the repo's branches, its `httpshare.*` settings or
  its git-annex log differ from the last refresh, so an idle repo costs one
  quick comparison.
- The refresh fetches into `data/www/<repo>`, checks out the branch, then
  runs `git annex get --from origin`. Because it's on the same filesystem,
  git-annex shares the content instead of duplicating it: current
  git-annex uses `cp --reflink=always` (btrfs, XFS); on filesystems
  without reflinks expect a full copy. That checkout is `annex.private`, so it never shows
  up in the dataset's location tracking.
- **Once a day** per repo (`DROP_UNUSED_INTERVAL`), the refresh also removes
  old file versions from the web copy. The bare repo keeps every version;
  this only tidies the web copy.
- Refreshes of the same repo are serialised (with `flock`), and triggers that
  arrive during a refresh are merged into one more pass.
- After a gitolite-admin push (and at container start), all changed repos are
  refreshed. This creates new checkouts, and removes checkouts for repos that
  were deleted or set to `httpshare.enabled = false`.
- Log: `data/git/.annex-checkout/log`. To refresh everything by hand:
  `podman compose exec -u git gitolite annex-checkout all --force`.

A file whose content hasn't reached the server yet shows up as a broken
link (HTTP 404) until it arrives. The `tdata` client always sends content
before the git push, so this doesn't happen with it.

## Client: `tdata`

For users, see the [user guide](docs/user-guide.md) (install, accounts,
everyday use, web access, troubleshooting). This section is the technical
summary.

Needs Python 3.13+, git, and git-annex. Install the package from this repo:

```bash
pip install ./client      # or: pipx install ./client
```

That gives `tdata` (command line) and `tdata-gui` (window; `tdata` with no
arguments also opens it).

```bash
tdata config server ssh://git@HOST:2222
tdata list
tdata create run42-cosmics ./my-data-folder -m "First cosmic run"
tdata checkout run42-cosmics                # downloads everything
tdata checkout run42-cosmics --no-data      # names only; then 'tdata get FILE'
cd run42-cosmics
tdata pull                                  # latest from the server
tdata update -m "Add calibration files"     # send local changes
tdata status
tdata web-password                          # set your password for the web side
tdata drop big/*.root                       # free space; the server keeps a copy
```

- **Checkouts are throwaway copies.** `tdata checkout` marks the copy
  `annex.private` (the server's git-annex records never mention it) and
  untrusted (git-annex never counts it as a backup of the data). A dataset
  made with `tdata create` is the original and stays a normal copy.
- **Rights are checked up front.** `create` stops with a message if you're
  not in `creators`, and `update` stops before committing anything if you can
  only read the dataset. `tdata status` and `tdata list` show your access.
  The GUI greys out Create and Update when the server says you can't use
  them, with the reason underneath; if the server can't be reached it
  leaves them on and the action itself reports the problem.
- Dataset names are used as-is on the server. `tdata config prefix data/`
  would put them all under one folder instead.
- Files over 64 kB go into git-annex. Smaller files (configs, notes, scripts)
  go into plain git so they can be diffed. The rule is written to
  `.gitattributes` when the dataset is created.
- Annexed files are read-only links. That protects the test data. To edit
  one, run `git annex unlock FILE` first.
- To use a particular key or ssh option, set `GIT_SSH_COMMAND`. `tdata`
  makes git-annex use it too (`GIT_ANNEX_USE_GIT_SSH=1`); git-annex
  ignores it otherwise.
- The GUI runs ssh in batch mode, so it can't prompt for a passphrase. Load
  your key into ssh-agent first.

### Installing git-annex on client machines

- **Linux**: your distro's `git-annex` package, or the standalone tarball.
- **macOS**: `brew install git-annex`. If you use Homebrew Python, the GUI also needs `brew install python-tk`.
- **Windows**: install Git for Windows, then the git-annex installer from
  <https://downloads.kitenet.net/git-annex/windows/current/>, which installs
  into Git's folder. On Windows, git-annex works on an "adjusted unlocked"
  branch because there are no symlinks. `tdata` switches to it after
  `create`, and `clone`/`init` do it automatically on checkout.
  Tested end to end on Windows 11 (create, checkout, update, pull, get,
  drop, web download); the GUI window itself is not yet confirmed visible.

## Releases

Versions come from git tags; there's no version number to edit anywhere.

1. Tag the commit on `main` and push the tag:
   ```bash
   git tag -a v0.2.0 -m "v0.2.0"
   git push origin v0.2.0
   ```
2. [.github/workflows/release.yml](.github/workflows/release.yml) then
   runs the full test workflow;
   builds the server image for linux/amd64 and pushes it to
   `ghcr.io/coo-detectors/coo_dataserver` as `0.2.0`, `0.2` and `latest`
   (a pre-release tag such as `v0.2.0-rc1` gets only its own tag); and
   creates a GitHub release with generated notes and the client wheel and
   sdist attached. Nothing is published if a test fails.

Images are only built for tags, never for ordinary pushes.

Where the version shows up:
- **Client:** `tdata --version` and the window title. The package takes
  it from the tag with setuptools-scm (`v0.2.0` gives `0.2.0`; later
  commits give e.g. `0.2.1.dev3+g1a2b3c4`). Installing from a git clone or
  a GitHub URL needs the tags, which a normal clone has.
- **Server image:** its tags, the `org.opencontainers.image.version`
  label, and the first line of the container log
  (`entrypoint: coo-dataserver 0.2.0`). Local builds say `dev` unless you
  pass `VERSION=$(git describe --tags --always --dirty)`.

**Once, after the first release:** GitHub makes a new package private even
when the repo is public. In the package's settings on GitHub (the
organization's Packages tab > `coo_dataserver` > Package settings), set
visibility to public, so servers can pull without a token.

## Tests

Both layers use Python's built-in `unittest`, so nothing needs installing
(pytest can run them too).

**Client unit tests** (any OS, no server or git-annex needed, under a
second). Run these on Windows and macOS machines too:

```bash
python3 -m unittest discover -s client/tests -v
```

**Server integration test** (Linux with podman, podman-compose, git,
git-annex and ssh; about 2 minutes with a cached image). It builds
`localhost/coo-dataserver:test`, starts the real `compose.yaml` on free
ports with throwaway keys in a temporary folder, runs the checks below in
order, and removes everything. It skips itself where those tools are
missing.

```bash
python3 -m unittest discover -s tests -v
```

GitHub Actions ([.github/workflows/tests.yml](.github/workflows/tests.yml))
runs the client tests on Linux and Windows (Python 3.13 and 3.14) and
the integration test on Ubuntu, on every push to `main` and every pull
request. macOS isn't covered: GitHub's hosted macOS runners repeatedly never
picked up jobs. Run the client tests on a Mac by hand.

`COO_TEST_SKIP_BUILD=1` reuses the last test image, and `COO_TEST_KEEP=1`
leaves the containers and data in place for inspection. The GUI check
needs Xvfb and Tkinter and is skipped without them.

## Status

`tests/test_server.py` repeats most of the checks below automatically.
Tested end to end on Fedora 45 images with rootless podman (SELinux on),
using git-annex 10.20261208 on the client:

- Server start-up: first start, then restarts on the same data.
- `ukm` adds users. The FlatKeys trigger rejects `team/carol`,
  `carol@lap.top` and `Carol_X`. Non-admins can't run ukm, and can't read
  `gitolite-admin`.
- `sskm add` / `confirm-add` work, store `alice@laptop.pub` flat, and
  `@my_laptop` is rejected.
- A direct admin push with `keydir/sub/x.pub` is refused by `VREF/NAME`,
  and a flat key is accepted.
- `tdata` create → list → checkout → update → pull between two users.
  Non-writers are refused until the owner runs `perms NAME + WRITERS user`.
- Roles: `roles` lists for anyone and refuses changes from non-admins.
  `tdata create` is refused until `roles add USER creators`; a reader's
  `tdata update` is refused before committing, and a raw `git push` is
  denied by gitolite; an uploader's update reaches the server and another
  user's `pull` gets it; after `roles del` the uploader is read-only again.
- GUI (under Xvfb): a reader sees Create and Update greyed with the
  reason; a creator in their own dataset sees both on; outside a dataset
  only Create follows the role; with the server down nothing is greyed.
- Checkouts are `annex.private` and untrusted: the server's `uuid.log`
  lists only the creator's copy and the server itself.
- Web side (Caddy with its local CA, rclone 1.76.1): no login or a wrong
  password gets 401. `tdata web-password` stores a bcrypt entry, after
  which the browser listing and downloads work. `.git*` paths return 404
  and are hidden from WebDAV listings, writes are refused, HSTS is sent,
  and a newly pushed file is visible within 2 s.
- HTTP-only folders: `git clone`, `tdata checkout` and `git push` on a
  plain folder get the HTTPS-only message, and no repo is created.
  `tdata list` shows the folder as "web only", it downloads over HTTPS,
  and the worker leaves it alone. The zip URL returns the plain listing.
- A plain `git annex copy --to origin`, with no push, updates the web copy
  within seconds (the `post-update-annex` hook fires). The 30 s periodic
  check skips unchanged repos.

Not tested: Windows and macOS clients (including their WebDAV drives),
real Let's Encrypt certificates, `docker compose` (the test used plain
podman commands), and filesystems without reflink support.
