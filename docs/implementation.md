# Implementation

How the server and the `tdata` client work inside. To run a server, see the
[deployment guide](deployment.md); to look after one, the
[administrator guide](admin-guide.md); to change the code, [development](development.md).

- [Overview](#overview)
- [Server image and containers](#server-image-and-containers)
- [Data layout](#data-layout)
- [gitolite: access and our additions](#gitolite-access-and-our-additions)
- [The web copy (annex-checkout)](#the-web-copy-annex-checkout)
- [Web side: rclone, logins, HTTPS](#web-side-rclone-logins-https)
- [HTTP-only folders](#http-only-folders)
- [The client (tdata)](#the-client-tdata)
- [Security notes](#security-notes)

## Overview

```
client ──ssh──▶ gitolite ── hooks ──▶ data/www/<repo> ◀── rclone (WebDAV/HTTP) ◀── reverse proxy or Caddy (HTTPS) ◀── browsers, drives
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

[compose.yaml](../compose.yaml) has three services:

| Service | Image | Does |
|---|---|---|
| `gitolite` | `ghcr.io/coo-detectors/coo_dataserver` (built from [Containerfile](../Containerfile)) | sshd + gitolite + git-annex, the hooks and the checkout worker |
| `webdav` | `docker.io/rclone/rclone:1.76.1` (pinned) | serves `data/www` read-only |
| `caddy` | `caddy` (only with `--profile caddy`) | HTTPS with Let's Encrypt, in front of rclone |

The server image is `fedora-minimal` (release set by the `FEDORA_VERSION`
build arg, default 45) with Fedora's `gitolite3`, `git-annex`,
`openssh-server` and `tini`. On top of that:

- `gitolite/` is copied to `/usr/local/share/coo-dataserver/`; its `local/`
  folder is gitolite's `LOCAL_CODE` (our commands, hooks, triggers).
- gitolite's `ukm` command is downloaded from upstream's `contrib/` (Fedora
  doesn't package it), pinned to the same gitolite release Fedora ships
  (`GITOLITE_VERSION`, currently v3.6.15).
- gitolite's `htpasswd` command is downloaded from the same release with one
  change: MD5 (`-mb`) becomes bcrypt (`-Bb`). The build fails if upstream's
  line ever changes, so the patch can't silently not apply.
- [server/entrypoint.sh](../server/entrypoint.sh) runs as PID 1 under tini.
  On every start it:
  1. creates the `data/` folders and sshd host keys (first start), and
     adjusts the `git` user to `GIT_UID`/`GIT_GID`;
  2. writes `/etc/coo-dataserver.env`, the settings the hooks read
     (`WWW_ROOT`, `REPO_BASE`, `SHARE_DEFAULT`, `WEB_URL`, ...);
  3. installs our `.gitolite.rc` (unless `GITOLITE_MANAGE_RC=0`) and sets
     `init.defaultBranch main` for the `git` user;
  4. first start: `gitolite setup -pk` with `ADMIN_KEY`, then replaces
     gitolite's sample config with ours ([gitolite.conf](../gitolite/gitolite.conf),
     [roles.conf](../gitolite/roles.conf)) once, by committing to the admin
     repo and running `gitolite push`. Later starts: plain `gitolite setup`,
     which reinstalls hooks into every repo and rewrites `authorized_keys`;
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
ssh: `help`, `desc`, `info`, `perms`, `writable`, `D`, `git-config`,
`git-annex-shell`, `ukm`, `sskm`, `htpasswd`, `web-only` and `roles`. It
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
    C       =   @creators       # create by pushing to a new name
    RW+     =   CREATOR         # the creator owns it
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
| `commands/web-only` | command | lists HTTP-only folders (used by `tdata list`) |
| `lib/Gitolite/Triggers/FlatKeys.pm` | INPUT trigger | rejects `ukm add`/`sskm` key names that aren't flat (`USER.pub`, `USER@LABEL.pub`) |
| `lib/Gitolite/Triggers/HttpOnly.pm` | INPUT trigger | stops git and git-annex access to HTTP-only names with a message |
| `hooks/common/post-receive` | repo hook | queues a web-copy refresh after every push |
| `hooks/common/post-update-annex` | repo hook | same, when git-annex records new content (e.g. `git annex copy --to` with no push) |
| `triggers/annex-checkout-all` | POST_COMPILE trigger | after a gitolite-admin push (and at start), refreshes all changed repos in the background |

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
  `synced/<branch>` is used if newer), then `git annex get --from origin`.
  The web copy is `annex.private` (it never appears in the dataset's
  location log) and `annex.thin`.
- **Cheap periodic checks:** `all` compares a fingerprint of each repo
  (refs, `httpshare.*` config, git-annex branch and journal) with the one
  saved at the last refresh, and only refreshes repos that changed. This
  catches content sent with a bare `git annex copy --to` when no hook fired.
- **Cleanup:** once per `DROP_UNUSED_INTERVAL` per repo, old file versions
  are dropped from the web copy (`git annex unused` / `dropunused`). The
  bare repo keeps every version.
- **Orphans:** `all` removes web copies of repos that were deleted or set to
  `httpshare.enabled = false`. Folders without `.git` (HTTP-only folders)
  are never touched.
- Refreshes of one repo are serialised with `flock`; triggers that arrive
  during a refresh are merged into one more pass.
- Log: `data/git/.annex-checkout/log`.

A file whose content hasn't reached the server yet is a broken link in the
web copy (HTTP 404) until it arrives. `tdata` always sends content before
the git push, so this doesn't happen with it.

## Web side: rclone, logins, HTTPS

- rclone runs `serve webdav /srv/www --read-only --htpasswd=/auth/htpasswd
  --copy-links --exclude=.git* --dir-cache-time=15s --disable-zip`, with
  `data/www` and `data/auth` mounted read-only. It follows annex links,
  hides `.git*`, refuses writes, and re-reads `htpasswd` when it changes.
- It publishes plain HTTP on `${WEB_BIND:-127.0.0.1}:${WEB_PORT:-8080}`, for
  a reverse proxy on the same host. HTTPS is the proxy's job, or Caddy's
  with `--profile caddy` ([server/Caddyfile](../server/Caddyfile): reverse
  proxy to rclone plus an HSTS header; logins are still checked by rclone).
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
which also stops anyone creating a dataset with that name. The `web-only`
command lists them for `tdata list`. A top-level folder that only groups
datasets (`group/` holding `group/run1`) isn't listed, but cloning `group`
still gets the message.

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
  with `create` is the original and stays a normal, trusted copy, with the
  neutral description `"<user>'s original copy"` (git-annex's default,
  `user@host:path`, would leak local account details).
- **Branches.** New datasets use `main`. `checkout` follows the server's
  HEAD; if that names a branch the repo doesn't have, it falls back to
  `main`, then `master`.
- **Content before names.** `update` and `create` run `git annex copy --to
  origin` before `git annex sync --no-content`, so the server's web copy
  never sees names without content.
- **`.gitattributes`** written by `create`: `* -text` (no line-ending
  conversion; Git for Windows' `core.autocrlf` would otherwise change small
  files), `annex.largefiles=largerthan=64kb`, and `.gitattributes` itself
  kept in git.
- **What to download.** `checkout` sets `git annex wanted . anything` (or
  `present` with `--no-data`); `pull` then runs `git annex get --auto`.
- **Rights first.** `rights()` parses gitolite's `info` output (C = may
  create, W = may push). `create` and `update` stop before changing anything
  if the user lacks the right; the GUI greys out the buttons (checked in a
  background thread, debounced).
- **ssh.** gitolite commands use the same ssh as git (`GIT_SSH_COMMAND`, if
  set); `tdata` sets `GIT_ANNEX_USE_GIT_SSH=1` so git-annex does too. The
  GUI runs ssh in batch mode, so keys with a passphrase must be in an agent.
- **Windows.** No symlinks, so git-annex uses an "adjusted unlocked"
  branch. `create` runs `git annex adjust --unlock` when the filesystem is
  crippled; `clone`/`init` do it automatically for checkouts.
- **Version.** From the git tag via setuptools-scm (`tdata --version`).

## Security notes

- sshd: keys only, only the `git` user, no TTY or forwarding
  ([server/sshd_config](../server/sshd_config)).
- `PerSourcePenalties no`: with rootless podman every client appears to come
  from the same address, so OpenSSH's per-address penalties would lock
  everyone out after a few failures. On a host where sshd sees real client
  addresses (rootful Docker, e.g. the DiskStation) they could be turned back
  on; that needs an image change.
- Web passwords: bcrypt at cost 5, cheap to check per WebDAV request but
  weaker if `htpasswd` leaked. rclone's port must never be published beyond
  the host: it's plain HTTP.
- `gitolite-admin` is readable only by the admin; the dataset wildcard rule
  would otherwise match it.
