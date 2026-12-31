# Implementation

How the server and the `tdata` client work inside. To run a server, see the
[deployment guide](deployment.md); to look after one, the
[administrator guide](admin-guide.md); to change the code, [development](development.md).

- [Overview](#overview)
- [Server image and containers](#server-image-and-containers)
- [Data layout](#data-layout)
- [gitolite: access and our additions](#gitolite-access-and-our-additions)
- [The web copy (annex-checkout)](#the-web-copy-annex-checkout)
- [Bringing in repositories (adopt-dataset)](#bringing-in-repositories-adopt-dataset)
- [Web side: rclone, logins, HTTPS](#web-side-rclone-logins-https)
- [HTTP-only folders](#http-only-folders)
- [The client (tdata)](#the-client-tdata)
- [Copies, trust and the append-only server](#copies-trust-and-the-append-only-server)
- [Security notes](#security-notes)

## Overview

```
client ──ssh──▶ gitolite ── hooks ──▶ data/www/<repo> ◀── rclone (WebDAV/HTTP) ◀── web (headers) ◀── reverse proxy or Caddy (HTTPS) ◀── browsers, drives
                 data/git/repositories/<repo>.git   (content shared via reflink/hard link)
```

- Every **dataset** is a bare git-annex repository managed by gitolite. Its
  content lives in the bare repo's annex.
- A **hook** keeps a plain checkout of every dataset, with all content
  present, under `data/www/<repo>`. That's the **web copy**.
- **rclone** serves `data/www` read-only over WebDAV and as browser pages.
  HTTPS comes from a reverse proxy in front (DSM on the DiskStation) or the
  optional **Caddy** service. Every request needs a login.
- **`tdata`** (Python, standard library only) runs git, git-annex and
  gitolite's ssh commands for users.

## Server image and containers

[compose.yaml](../compose.yaml) has four services:

| Service | Image | Does |
|---|---|---|
| `gitolite` | `ghcr.io/coo-detectors/coo_dataserver` (built from [Containerfile](../Containerfile)) | sshd + gitolite + git-annex, the hooks and the checkout worker |
| `webdav` | `docker.io/rclone/rclone:1.76.1` (pinned) | serves `data/www` read-only |
| `web` | `caddy` | plain HTTP in front of rclone; adds security headers |
| `caddy` | `caddy` (only with `--profile caddy`) | HTTPS with Let's Encrypt, in front of `web` |

The server image is `fedora-minimal` (release set by the `FEDORA_VERSION`
build arg, default 45) with Fedora's `gitolite3`, `git-annex`,
`openssh-server` and `tini`. On top of that:

- `gitolite/` is copied to `/usr/local/share/coo-dataserver/`; its `local/`
  folder is gitolite's `LOCAL_CODE` (our commands, hooks, triggers).
- Three more commands come from gitolite itself; see
  [Commands taken from gitolite](#commands-taken-from-gitolite).
- [server/entrypoint.sh](../server/entrypoint.sh) runs as PID 1 under tini.
  On every start it:
  1. creates the `data/` folders and sshd host keys (first start), and
     adjusts the `git` user and the files' owner to `GIT_UID`/`GIT_GID`;
  2. writes `/etc/coo-dataserver.env`, the settings the hooks read
     (`WWW_ROOT`, `REPO_BASE`, `SHARE_DEFAULT`, `WEB_URL`, ...);
  3. installs our `.gitolite.rc` (unless `GITOLITE_MANAGE_RC=0`) and sets
     `init.defaultBranch main` for the `git` user;
  4. first start: `gitolite setup -pk` with `ADMIN_KEY`, then replaces
     gitolite's sample config with ours ([gitolite.conf](../gitolite/gitolite.conf),
     [roles.conf](../gitolite/roles.conf)) once, by committing to the admin
     repo and running `gitolite push`. Later starts: plain `gitolite setup`,
     which reinstalls hooks into every repo and rewrites `authorized_keys`.
     `data/git/.coo-dataserver-conf-installed` marks the first start as
     finished; without it, the next start repeats what's missing (and keeps
     a config that is already ours). git lock files left in the admin repo
     by a killed container are removed first;
  5. starts the periodic re-sync loop (`RESYNC_INTERVAL`) and sshd.
- The image's version (from the git tag) is in the
  `org.opencontainers.image.version` label and the first log line
  (`entrypoint: coo-dataserver 0.2.0`).

## Data layout

Everything persistent is under `./data` on the host, mounted at `/data`:

| Path | What |
|---|---|
| `data/git/` | gitolite's home: `repositories/` (bare repos), `.gitolite/` (keys, compiled config, logs), `.gitolite.rc` |
| `data/git/.annex-checkout/` | checkout worker state: `log`, locks, fingerprints, pending queue |
| `data/www/` | one web copy per dataset, plus any HTTP-only folders |
| `data/ssh/` | sshd host keys (keep them, or clients see a changed key) |
| `data/auth/htpasswd` | web passwords (bcrypt) |
| `data/caddy/` | Caddy's certificates, if Caddy is used |

Repos and web copies are on **one mount**, so git-annex can share content
between them (reflink on btrfs/XFS, else hard link or copy) instead of
storing everything twice.

## gitolite: access and our additions

[gitolite/gitolite.rc](../gitolite/gitolite.rc) enables these commands over
ssh: `help`, `desc`, `info`, `perms`, `writable`, `git-config`,
`git-annex-shell`, `ukm`, `sskm`, `htpasswd`, `web-only`, `roles` and
`remove-user`. It
also allows `httpshare.*` repo config from gitolite.conf
(`GIT_CONFIG_KEYS`), and defines the per-dataset `READERS` and `WRITERS`
roles that `perms` manages.

### Access rules

[gitolite.conf](../gitolite/gitolite.conf), installed once at first start:

```
include "roles.conf"            # @creators, @uploaders (managed by 'roles')

repo gitolite-admin             # admin only; VREF/NAME keeps keydir/ flat
    ...
    -   =   @all                # deny: the dataset rule below matches this name too

repo [a-zA-Z0-9].*              # datasets: wildcard ("wild") repos
    C       =   @creators       # create by pushing to a new name (only pushing:
                                # gitolite.rc has no-create-on-read)
    RW      =   CREATOR         # the creator owns it (no rewinds: RW, not RW+)
    RW      =   WRITERS @uploaders
    R       =   @all
```

Datasets are gitolite [wild repos](https://gitolite.com/gitolite/wild.html):
creating one records its creator in the repo's `gl-creator` file, and the
creator manages its `WRITERS`/`READERS` with `perms`. Dataset names may use
letters, digits, `_`, `.`, `-`, `+` and `/`, starting with a letter or digit
(gitolite's own rule).

### Our additions (in `gitolite/local/`)

| File | Kind | Does |
|---|---|---|
| `commands/roles` | command | `roles add/del USER creators|uploaders`: rewrites `conf/roles.conf` in the admin repo and runs `gitolite push`, as ukm does |
| `commands/remove-user` | command | removes a user's keys (also `sskm`'s unconfirmed ones in `keydir/zzz-marked/`), roles and web password |
| `commands/web-only` | command | lists HTTP-only folders (used by `tdata list`) |
| `lib/Gitolite/Triggers/FlatKeys.pm` | INPUT trigger | rejects `ukm add`/`sskm` key names that aren't flat (`USER.pub`, `USER@LABEL.pub`); lets keys that aren't confirmed run only `sskm` |
| `lib/Gitolite/Triggers/HttpOnly.pm` | INPUT trigger | stops git and git-annex access to HTTP-only names with a message |
| `lib/Gitolite/Triggers/NewDataset.pm` | PRE_CREATE trigger | refuses new names below somebody else's dataset or an HTTP-only folder, or above somebody else's dataset |
| `hooks/common/post-receive` | repo hook | after every push: if the git-annex branch changed, untrusts new copies (`/usr/local/bin/annex-untrust-new`); then queues a web-copy refresh |
| `hooks/common/post-update-annex` | repo hook | same, when git-annex records new content (e.g. `git annex copy --to` with no push) |
| `triggers/annex-checkout-all` | POST_COMPILE trigger | after a gitolite-admin push (and at start), refreshes all changed repos in the background |

### Commands taken from gitolite

The image build adds three of gitolite's commands to `local/commands/`. A
command there is used instead of gitolite's own.

| Command | From | Change |
|---|---|---|
| `ukm` | downloaded from gitolite's `contrib/`, which Fedora doesn't package | none |
| `htpasswd` | Fedora's `gitolite3` package | [patch](../gitolite/patches/htpasswd.patch): MD5 (`-mb`) becomes bcrypt (`-Bb`) |
| `git-annex-shell` | Fedora's `gitolite3` package | [patch](../gitolite/patches/git-annex-shell.patch): passes git-annex the repo's full folder name (`run1.git`, not `run1`); otherwise creating `run1/calib` makes a folder `run1` that hides `run1.git` from git-annex |

- **The patches** are applied with `git apply`, which fails the build if the
  lines around a change differ. After a gitolite update that does this, make
  the change again on the new file and save the new diff.
- **The `ukm` download** is retried for about a minute and must match a
  checksum. When Fedora moves to a newer gitolite (`rpm -q gitolite3` in the
  container), update `GITOLITE_VERSION` and `UKM_SHA256` in the
  [Containerfile](../Containerfile).

Why triggers for key names: `ukm` and `sskm` commit with `gitolite push`,
which bypasses access rules, so the `VREF/NAME` rule in gitolite.conf only
covers direct pushes to `gitolite-admin`. Key name rules: USER is lowercase
letters, digits, `.` and `-`; LABEL is lowercase letters, digits and `-` (a
`.` would make gitolite read `alice@lap.top` as a user; `_` is rejected by
gitolite for key files). `ukm del` is always allowed, so a bad key can be
removed.

## The web copy (annex-checkout)

[server/annex-checkout](../server/annex-checkout) keeps `data/www/<repo>` in
step with each bare repo:

- **Triggers:** the two hooks queue a refresh of their repo; the
  POST_COMPILE trigger and the periodic loop run `annex-checkout all`.
  Pushes never wait for a refresh.
- **Refresh:** fetch from the bare repo, check out the branch (repo config
  `httpshare.branch`, else the repo's HEAD, else `main`, else `master`;
  `synced/<branch>` is used if it has everything
  `<branch>` has), then `git annex get --from origin`.
  The web copy is `annex.private` (it never appears in the dataset's
  location log) and `annex.thin`.
- **Retries:** if content that the server has couldn't be fetched (e.g. the
  disk was full), the log says so and the refresh counts as failed, so the
  next `all` tries again. With `RESYNC_INTERVAL=0` that is the next restart
  or admin change.
- **Cheap periodic checks:** `all` compares a fingerprint of each repo
  (HEAD, refs, `httpshare.*` config, git-annex branch and journal) with the one
  saved at the last refresh, and only refreshes repos that changed. This
  catches content sent with a bare `git annex copy --to` when no hook fired.
- **Cleanup:** once per `DROP_UNUSED_INTERVAL` per repo, old file versions
  are dropped from the web copy (`git annex unused` / `dropunused`). The
  bare repo keeps every version.
- **Orphans:** `all` removes web copies of repos that were deleted or set to
  `httpshare.enabled = false`.
- **Only its own folders:** the worker changes or removes a folder only if
  its `.git` has the bare repo of the same name as `origin`. Everything else
  in `data/www` is left alone, including HTTP-only folders that contain a git
  repository or have the same name as a dataset. If such a folder is in the
  way of a shared dataset, the log says so and the dataset isn't published.
- **Links:** rclone follows links, since annexed files are links. So links
  that point outside their dataset or into a `.git` (other than to the
  dataset's own annexed content) are left out of the web copy, and named in
  the log ([server/annex-unsafe-links](../server/annex-unsafe-links)). They
  are filtered out before the checkout, so they never exist in `data/www`.
  Absolute links and links with `..` after a folder name are left out too.
- **Only its own place:** a dataset isn't published if its folder is, or is
  below, a link, or if it would be new inside a folder of plain data. Plain
  data that arrives next to an existing web copy doesn't stop its updates.
  The log says why. (The `NewDataset` trigger already refuses such names when
  a dataset is created; a link or plain folder can appear later.)
- **Nested names:** datasets `run1` and `run1/calib` can both exist; the
  second one's web copy sits inside the first one's folder, and refreshing
  or removing one leaves the other. If `run1` also has its own `calib`
  folder, the two clash on the web (the datasets themselves are fine).
- Refreshes of one repo are serialised with `flock`; triggers that arrive
  during a refresh are merged into one more pass.
- Log: `data/git/.annex-checkout/log`.

A file whose content hasn't reached the server yet is a broken link in the
web copy (HTTP 404) until it arrives. `tdata` always sends content before
the git push, so this doesn't happen with it.

## Bringing in repositories (adopt-dataset)

[server/adopt-dataset](../server/adopt-dataset) turns an existing bare
git-annex repository into a dataset. It runs as root in the container.

- **The original is only read.** Everything happens to a copy in
  `data/git/.adopt/`, which neither gitolite nor the worker looks at. It's
  moved into `repositories/` in one step once all checks have passed, and
  deleted otherwise.
- **Checks:** `rsync -c` compares copy and original; `git fsck`; `git annex
  fsck`. The last one also fails for content that was never there, so its
  exit code says little. Instead, it must not have moved anything to
  `annex/bad`, and must have reported success for every content file.
- **Names:** gitolite's PRE_CREATE trigger doesn't run here, so the script
  has the rules of `NewDataset.pm` and `annex-checkout` itself. Keep the
  three in step.
- **Not taken over:** the original's hooks, the `gl-perms` of another
  gitolite, and all git settings except those that say how the repository is
  stored. Others could make git ignore gitolite's `update` hook
  (`core.hooksPath`) or name programs to run.
- **Hooks first:** the copy gets the server's `update` and `post-receive`
  hooks before it's moved into place, so it never accepts a push without them.
- **Same UUID:** the dataset keeps the original's git-annex UUID, so existing
  location records stay right. That's why the original mustn't be used
  any more, and why a UUID that's already on the server is refused.

## Web side: rclone, logins, HTTPS

- rclone runs `serve webdav /srv/www --read-only --htpasswd=/auth/htpasswd
  --copy-links --exclude=.git* --dir-cache-time=15s --disable-zip`, with
  `data/www` and `data/auth` mounted read-only. It follows annex links,
  hides `.git*`, refuses writes, and re-reads `htpasswd` when it changes.
- rclone isn't published. The `web` service ([server/Caddyfile.web](../server/Caddyfile.web))
  passes everything to it, adds security headers to the replies (rclone and
  DSM's proxy can't), and publishes plain HTTP on `${WEB_BIND:-127.0.0.1}:${WEB_PORT:-8080}`, for
  a reverse proxy on the same host. HTTPS is the proxy's job, or Caddy's
  with `--profile caddy` ([server/Caddyfile](../server/Caddyfile): reverse
  proxy to `web` plus an HSTS header; logins are still checked by rclone).
- **Web logins** are gitolite user names. Each user sets their own password
  with gitolite's `htpasswd` command over ssh (patched to bcrypt, see
  above); `tdata web-password` wraps it. bcrypt cost is `htpasswd`'s default
  (5).
- Every user with a web password can read every published dataset, as over
  ssh. `httpshare.enabled = false` keeps a dataset off the web side.

## HTTP-only folders

A folder in `data/www` without `.git` is served like a dataset but isn't
one. The `HttpOnly` trigger stops `git clone`/`push`, `tdata checkout` and
git-annex on that name with `'NAME' is served over HTTPS only ... WEB_URL/NAME/`,
which also stops anyone creating a dataset with that name. (If a dataset of
that name already exists, e.g. one not shared on the web, the trigger lets
it through.) The `web-only`
command lists them for `tdata list`: every top-level folder except web copies
and folders that hold nothing but web copies (`group/` holding `group/run1`).
Plain folders that contain a git repository, or are one, are listed too.
Cloning `group` still gets the message; cloning a plain folder that is itself
a git repository gets gitolite's usual refusal instead.

## The client (tdata)

[client/src/tdata/](../client/src/tdata/): `core.py` (all operations),
`cli.py` (argparse front end), `gui.py` (Tkinter window). Standard library
only; needs git and git-annex on PATH. Every operation is a sequence of
git, git-annex and ssh commands; the [user guide](user-guide.md#11-doing-it-with-git-and-git-annex-directly)
lists them.

Design points:

- **Checkouts are throwaway.** `checkout` sets `annex.private` *before*
  `git annex init` (so the server's records never mention the copy) and
  marks it untrusted (git-annex never counts it as a backup). A dataset made
  with `create` is the original: a normal, recorded copy with the neutral
  description `"<user>'s original copy"` (git-annex's default,
  `user@host:path`, would leak local account details). The server untrusts
  it on its first push, like any copy nobody chose to count.
- **Branches.** New datasets use `main`. `checkout` follows the server's
  HEAD; if that names a branch the repo doesn't have, it falls back to
  `main`, then `master`.
- **Content before names.** `update` and `create` run `git annex copy --to
  origin` before `git annex sync --no-content`, so the server's web copy
  never sees names without content.
- **`.gitattributes`** written by `create`: `* -text` (no line-ending
  conversion; Git for Windows' `core.autocrlf` would otherwise change small
  files), `annex.largefiles=largerthan=64kb`, and `.gitattributes` itself
  kept in git. Later lines win, so in an existing file the size rule goes
  first (the folder's own `annex.largefiles` rules override it) and
  `* -text` last (it overrides e.g. `* text=auto`).
- **No repositories inside a dataset.** `git add` stores only a pointer to
  one, so `create` and `update` stop if `git ls-files --others` lists any
  (as `NAME/`). Ignored ones and pointers already committed are left alone.
- **`create` can continue.** It sets `tdata.creating=true` in the dataset's
  git config while it runs; if that's still there, `create` repeats the
  steps that weren't finished. An existing name is refused, unless the
  dataset on the server is empty or shares history with the folder, i.e. an
  earlier try already pushed it.
- **What to download.** `checkout` sets `git annex wanted . anything` (or
  `present` with `--no-data`); `pull` then runs `git annex get --auto`.
- **Dropped files.** `drop` notes the paths it removed in
  `.git/tdata-dropped.json`, and `get` takes them off again. If any are
  noted, `pull` gives `git annex get --auto --batch` the other missing files
  instead of `.`. Files that are back (e.g. after a plain `git annex get`)
  are forgotten. A full copy ignores the list.
- **Clashes.** If the same small file changed on both sides, `git annex sync`
  still pushes this side's commits, as `synced/main`, and everybody else's
  sync then fails on the same conflict. So `_merge` (used by `pull`, `update`
  and `create`) fetches and does a trial merge (`git merge-tree`, git 2.38 or
  newer) first, and stops before merging or sending. If a clashing
  `synced/main` is on the server already, from somebody using git-annex
  directly, it merges only `main` (`git annex merge origin/main`) and says
  so. The server deliberately doesn't refuse `synced/main`: plain git-annex
  must keep working. While such a branch waits there, `sync` with an older
  git-annex (such as 10.20240129) reports a failure although everything
  except its extra copy, `synced/main`, arrived; `_send` then checks what the
  server has. Files in git-annex can't clash: it keeps both versions
  (`NAME.variant-XXXX`), and `tdata` lists them. What's left is the moment
  between the trial merge and the push.
- **Only `update` and `create` commit.** `pull` syncs with `--no-commit`
  (git-annex would otherwise commit local edits), and stops if git can't
  merge without overwriting them. `status` also counts commits that aren't
  on the server.
- **Rights first.** `rights()` parses gitolite's `info` output (C = may
  create, W = may push). `create` and `update` stop before changing anything
  if the user lacks the right; the GUI greys out the buttons (checked in a
  background thread, debounced).
- **ssh.** git, git-annex and `tdata`'s own gitolite commands use the same
  ssh, chosen in git's order: `GIT_SSH_COMMAND`, `core.sshCommand`,
  `GIT_SSH`. git-annex doesn't read `core.sshCommand`, so `Runner` passes it
  on as `GIT_SSH_COMMAND`, with `GIT_ANNEX_USE_GIT_SSH=1`. It reads only the
  global and system settings, not those of the repository it happens to be
  started in. A dataset's own
  `core.sshCommand` counts for git and git-annex in that dataset. The
  GUI adds `-o BatchMode=yes` to it (if it's OpenSSH), so keys with a
  passphrase must be in an agent.
- **UTF-8.** `Runner` exchanges UTF-8 with every command it runs. Python's
  default on Windows is the code page, which garbles folder names, file names
  and web passwords with characters like `é`.
- **Windows.** No symlinks, so git-annex uses an "adjusted unlocked"
  branch. `create` runs `git annex adjust --unlock` when the filesystem is
  crippled; `clone`/`init` do it automatically for checkouts. On such a
  branch git-annex merges into `main` first and into the files second. If
  the second step fails (local edits in the way), it still records the merge
  as done and never brings those changes in. So when a sync fails and the
  files are as they were, `_merge_with` puts `main`, `refs/basis/adjusted/...` and
  the adjusted branch back to where they were, and the next one merges again.
- **Download size.** Before a full `checkout` downloads anything, it adds
  up the sizes in git-annex's keys of the files not present (`git annex
  find --not --in=here --format='${bytesize}\n'`), prints the total, and
  (on a terminal or in the window) asks yes / no (names only) / always. The
  "always" answer sets `tdata.askbeforedownload=false` in the global git
  config; `--yes` skips the question once.
- **Full copies.** `checkout --full-copy LABEL` checks write access first,
  then: no `annex.private`; `annex init "LABEL (full copy)"`; `semitrust
  here` *before* the first push (so the server's untrust hook leaves it
  alone); `group here backup` + `wanted here standard` (keep everything);
  `tdata.fullcopy=true` in the repo config; `get`; then `sync --only-annex
  --no-content origin` to report. `pull` repeats that report after its
  `get --auto`.
- **Version.** From the git tag via setuptools-scm (`tdata --version`).

## Copies, trust and the append-only server

The server's copy is the master copy. Two server-side rules make sure no
other copy is relied on unless someone chose it, and that the master copy
can't be lost over ssh:

- **Append-only content.** gitolite.rc sets
  `GIT_ANNEX_SHELL_APPENDONLY=true`, which git-annex-shell honours: content
  can be stored but never removed through it (`drop`/`move --from origin`
  fail). git-annex's docs recommend pairing this with no history rewrites,
  so gitolite.conf gives owners `RW` (not `RW+`), and gitolite's `D`
  command is not enabled. Admins remove content or datasets on the server
  directly.
- **New copies are untrusted.** git-annex has no setting that makes new
  clones untrusted by default; a copy is "semitrusted" (counted) unless
  someone says otherwise. So when a push changes the git-annex branch,
  [server/annex-untrust-new](../server/annex-untrust-new) runs in the
  bare repo: every UUID in `uuid.log` with no entry in `trust.log`, except
  the server's own, is marked untrusted (`git annex untrust UUID`, committed
  to the server's git-annex branch; clients merge it at their next sync).
  On a dataset's first push the server repo isn't git-annex-initialised
  yet, so the script initialises it (`"coo-dataserver (master copy)"`).
  Turned off with `UNTRUST_NEW_COPIES=false`.
- **Deliberate copies count.** Anything with a trust entry is left alone:
  full copies set `semitrust here` before their first push, and admins can
  `semitrust`, `untrust` or mark `dead` any copy from a clone with write
  access.

Ordinary `tdata checkout`s are `annex.private` and untrust themselves, so
they never reach the server's records at all; the hook is what catches
`tdata create` originals and clones made by hand.

These rules are in the initial gitolite.conf, which is installed once at
first start: a server first started with an older image keeps its
`RW+ = CREATOR` line until the admin repo is edited.

## Security notes

- Datasets can hold web pages with scripts, written by any uploader. The
  `web` service sends `Content-Security-Policy: sandbox` (except for PDFs), so
  browsers don't let them act as the server's host name, which on the
  DiskStation is also DSM's. They can still show whatever they like, such as a
  false login form.
- `tdata` puts a file name in a command it tells people to paste only if the
  name is made of characters that no shell changes (`SAFE_NAME`).
- A dataset can ask git-annex to switch on special remotes, and those can run
  programs. So every `git annex init`, here and in `tdata`, has
  `--no-autoenable` (git-annex 10.20220624 or newer). `annex-untrust-new`
  initialises the server's repo even with `UNTRUST_NEW_COPIES=false`, so that
  git-annex-shell doesn't do it without that option.
- A key added or deleted with `sskm` but not confirmed logs in as
  `zzz-marked-for-add-USER` (or `-del-`), which `@all` in gitolite.conf
  includes. `FlatKeys` lets such names run only `sskm`.
- The web password file is mounted in the rclone container, so anything that
  makes rclone read outside `data/www` would expose it. Links in datasets
  are filtered (see [the web copy](#the-web-copy-annex-checkout)); links in
  HTTP-only folders, which only admins can put there, are not.
- sshd: keys only, only the `git` user, no TTY or forwarding
  ([server/sshd_config](../server/sshd_config)).
- `PerSourcePenalties no`: with rootless podman every client appears to come
  from the same address, so OpenSSH's per-address penalties would lock
  everyone out after a few failures. On a host where sshd sees real client
  addresses (rootful Docker, e.g. the DiskStation) they could be turned back
  on; that needs an image change.
- Web passwords: bcrypt at cost 5, cheap to check per WebDAV request but
  weaker if `htpasswd` leaked. The plain HTTP port must never be published beyond
  the host: it's plain HTTP.
- `gitolite-admin` is readable only by the admin; the dataset wildcard rule
  would otherwise match it.
