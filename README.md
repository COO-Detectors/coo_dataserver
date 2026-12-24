# coo_dataserver

A small server for git-annex datasets (detector test data), plus a
simple client for people who don't know git-annex.

- **gitolite** handles ssh access and permissions.
- **git-annex** stores the large files.
- A **hook** keeps a plain checkout of every repo, with all content present,
  under `data/www/<repo>`. **nginx** serves that folder read-only over HTTP.
- **`client/`** is the `coo-tdata` Python package (standard library only):
  the `tdata` command and a Tkinter window (`tdata-gui`) for create /
  checkout / pull / update.

```
client ──ssh──▶ gitolite container ── post-receive ──▶ data/www/<repo> ◀── nginx (HTTP)
                 data/git/repositories/<repo>.git         (hard links to annexed content)
```

## Layout

| Path | What |
|---|---|
| `Containerfile`, `compose.yaml` | server image (fedora-minimal) and the two services |
| `server/` | entrypoint, sshd config, checkout worker (`annex-checkout`), nginx config |
| `gitolite/` | our gitolite additions: rc, initial conf, hooks, triggers, FlatKeys trigger |
| `client/` | `coo-tdata` Python package |

## Server

```bash
mkdir -p data/www
export ADMIN_KEY="$(cat ~/.ssh/id_ed25519.pub)"   # first start only
podman compose up -d --build                      # or: docker compose up -d --build
```

- ssh: port 2222 (`SSH_PORT`), HTTP: port 8080 (`HTTP_PORT`)
- Everything persistent is under `./data`: `git/` is the gitolite home,
  `www/` holds the served checkouts, `ssh/` holds the host keys.
  Repos and checkouts share one mount so content is hard-linked, not copied.
- Back up `data/git`. You can always rebuild `data/www`.

The image is based on `fedora-minimal` (release set by the `FEDORA_VERSION`
build arg, default 45). It uses Fedora's `gitolite3`, `git-annex`,
`openssh-server` and `tini` packages.

### Settings (compose `environment:`)

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_KEY` / `ADMIN_KEY_FILE` | | admin public key, used on first start |
| `ADMIN_NAME` | `admin` | gitolite name for that key |
| `SHARE_DEFAULT` | `true` | publish repos over HTTP unless the repo's config says otherwise |
| `RESYNC_INTERVAL` | `600` | seconds between checks for changes the hooks missed; 0 = off |
| `DROP_UNUSED_INTERVAL` | `86400` | seconds between removals of old content from each web copy; 0 = never |
| `GIT_UID` / `GIT_GID` | 1000 | match ownership of `./data` on the host |
| `GITOLITE_MANAGE_RC` | `1` | 0 = keep your own edits to `data/git/.gitolite.rc` |

### Access rules

On first start the server installs [gitolite/gitolite.conf](gitolite/gitolite.conf):

- **Any user can create a dataset** by pushing to a new name (`tdata create`
  does this). The creator owns it and can add collaborators:
  `ssh -p 2222 git@HOST perms NAME + WRITERS alice`.
- **Everyone with a key can read every dataset.**
- **Only the admin can touch `gitolite-admin`.** The catch-all dataset rule
  also matches that name, so the config has an explicit deny rule for it.

Per-repo overrides need a line in that config, for example
`config httpshare.enabled = false` (never publish over HTTP) or
`config httpshare.branch = main` (publish that branch instead of HEAD).

**Everything published under `data/www` is public over HTTP, with no login.**
Add authentication in `server/nginx.conf`, or set
`httpshare.enabled = false` on a repo, if that's not what you want.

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
  runs `git annex get --from origin`. It hard-links the content because it's
  on the same filesystem. That checkout is `annex.private`, so it never shows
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

Needs Python 3.8+, git, and git-annex. Install the package from this repo:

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
tdata drop big/*.root                       # free space; the server keeps a copy
```

- Dataset names are used as-is on the server. `tdata config prefix data/`
  would put them all under one folder instead.
- Files over 64 kB go into git-annex. Smaller files (configs, notes, scripts)
  go into plain git so they can be diffed. The rule is written to
  `.gitattributes` when the dataset is created.
- Annexed files are read-only links. That protects the test data. To edit
  one, run `git annex unlock FILE` first.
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
  **This path has not been tested yet.**

## Status / not yet tested

- The checkout worker was tested with plain git repos: create, update,
  delete, disabled repo, orphan cleanup, and skipping unchanged repos in
  the periodic check.
- The container images, gitolite integration, and every git-annex step
  (server and client) have **not** been run yet. The machine this was written
  on had neither podman nor git-annex. Do a first full test with a real
  `compose up` and one create → checkout → update → pull cycle.
- ukm is downloaded from gitolite's GitHub release tag at build time
  (`GITOLITE_VERSION`, default v3.6.15 to match Fedora's gitolite3).
  It hasn't been run yet, and neither have the key-name trigger inside
  gitolite and the `VREF/NAME` rule. The trigger's checks were tested on
  their own against sample commands.
- Untested assumptions: `post-update-annex` firing on the bare repo for
  `git annex copy --to` without a later push (the periodic check covers it
  either way), and Windows behaviour.
