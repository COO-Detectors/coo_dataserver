# Deployment guide

Installing, configuring and upgrading the COO data server. Once it's
running, see the [administrator guide](admin-guide.md) for users, rights
and datasets.

- [What you need](#what-you-need)
- [Quick start (any Linux host)](#quick-start-any-linux-host)
- [Settings](#settings)
- [HTTPS](#https)
- [Getting the server image](#getting-the-server-image)
- [Synology DiskStation](#synology-diskstation)
- [Upgrading](#upgrading)
- [Backups](#backups)
- [Not tested yet](#not-tested-yet)

## What you need

- A Linux host (x86_64) with **Docker** and `docker compose`, or **podman**
  and `podman-compose`. The server image is only built for linux/amd64.
- Disk space for the data, preferably on **btrfs or XFS**: the web copies
  then share disk blocks with the datasets (reflinks) instead of taking the
  space twice. On other filesystems expect hard links or full copies.
- Two ports reachable by users: **ssh** (default 2222) and **HTTPS** (any
  port, e.g. 4443). The plain HTTP port (8080) stays on the host.
- An **HTTPS certificate** for the server's public name, provided by a
  reverse proxy on the host, or by the bundled Caddy (see [HTTPS](#https)).
- The **admin's ssh public key** for the first start.

## Quick start (any Linux host)

Pick the newest version on the
[releases page](https://github.com/COO-Detectors/coo_dataserver/releases)
and use it instead of `0.1.0-alpha.3` below (in all four places).

```bash
git clone https://github.com/COO-Detectors/coo_dataserver.git
cd coo_dataserver
mkdir -p data/www data/auth
cat > .env <<'EOF'
ADMIN_KEY=ssh-ed25519 AAAA... you@laptop
WEB_URL=https://data.example.org:4443
SSH_PORT=2222
IMAGE_TAG=0.1.0-alpha.3
EOF
# the server image, from the release (see "Getting the server image"):
curl -LO https://github.com/COO-Detectors/coo_dataserver/releases/download/v0.1.0-alpha.3/coo_dataserver-image-0.1.0-alpha.3.tar.gz
docker load -i coo_dataserver-image-0.1.0-alpha.3.tar.gz
docker compose up -d          # or: podman-compose up -d
docker compose logs gitolite  # first line shows the version
```

Then, from your own computer:

```bash
ssh -p 2222 git@data.example.org info    # greets you as 'admin'
```

Only `compose.yaml`, `server/Caddyfile.web` and `.env` are needed on the server
(plus `server/Caddyfile` if you use the bundled Caddy for HTTPS). The server image comes from the
release file; rclone and Caddy are pulled from Docker Hub. `ADMIN_KEY` is
only read on the first
start (when `data/git` is empty); later changes go through `ukm`. If the
first start is interrupted or stops with an error, fix the cause and start
it again: it carries on.

The web side listens on `127.0.0.1:8080` until you put HTTPS in front of it.

## Settings

Put these in `.env` next to `compose.yaml` (or in the environment):

| Variable | Default | Meaning |
|---|---|---|
| `IMAGE_TAG` | `latest` | server release to run, e.g. `0.2.0` or `0.1.0-alpha.3`. Always set it: `latest` only exists once there's a release that isn't a pre-release |
| `ADMIN_KEY` | | admin public key (one line), used on first start only |
| `ADMIN_KEY_FILE` | | instead of `ADMIN_KEY`: a file with that key. The path is the one inside the container, where `data/` is `/data`: copy the key to `data/admin.pub` and set `/data/admin.pub` |
| `ADMIN_NAME` | `admin` | gitolite name for that key (lowercase letters, digits, `.`, `-`) |
| `WEB_URL` | `https://DOMAIN` | public web address, with the port if not 443; shown in messages |
| `SSH_PORT` | `2222` | published ssh port |
| `WEB_BIND` / `WEB_PORT` | `127.0.0.1` / `8080` | where the plain HTTP port is published, for a reverse proxy on the same host. Never publish it beyond the host |
| `GIT_UID` / `GIT_GID` | `1000` | owner of the files in `data/`, to match a host user. Can be changed later: the next start changes the owner of everything, which takes a while with many files |
| `SHARE_DEFAULT` | `true` | publish datasets on the web side unless a dataset is set otherwise |
| `UNTRUST_NEW_COPIES` | `true` | mark copies the server hasn't been told to trust as untrusted, so only the server and deliberate full copies count (see the admin guide's "Copies and trust") |
| `RESYNC_INTERVAL` | `600` | seconds between checks for changes no hook saw; `0` = off |
| `DROP_UNUSED_INTERVAL` | `86400` | seconds between removals of old file versions from the web copies; `0` = never |
| `GITOLITE_MANAGE_RC` | `1` | `0` = keep your own edits to `data/git/.gitolite.rc` |
| `DOMAIN` | `localhost` | Caddy only: public DNS name for the certificate |
| `HTTP_PORT` / `HTTPS_PORT` | `80` / `443` | Caddy only: published ports |

## HTTPS

Users reach the web side over HTTPS only. Pick one:

**A reverse proxy on the same host (recommended; what the DiskStation
uses).** Proxy `https://NAME:PORT/` to `http://127.0.0.1:8080/`. rclone
checks the logins, so the proxy only needs to pass the `Authorization`
header and WebDAV's request methods through (most do by default). Turn on
HSTS in the proxy if it can.

**Web pages in datasets.** Datasets can hold web pages with scripts, written by
any uploader. The `web` service adds two headers to every reply (one of them
not for PDFs), which make browsers keep such pages away from other services
under the same host name, such as DSM. Your proxy must pass them on, as
proxies normally do. Check it with your web login, through the public address:

```bash
curl -sI -u USER https://data.example.org:4443/ | grep -i -e content-security -e nosniff
```

It should print `Content-Security-Policy: sandbox ...` and
`X-Content-Type-Options: nosniff`.

**The bundled Caddy.** Caddy gets a Let's Encrypt certificate itself:

```bash
mkdir -p data/caddy
# in .env: DOMAIN=data.example.org
docker compose --profile caddy up -d     # use --profile caddy with every compose command
```

Let's Encrypt only checks ports **80 and 443** from the internet, so this
only works if both reach Caddy (directly or forwarded to `HTTP_PORT` and
`HTTPS_PORT`). You can't move it to other ports. Rootless podman can't bind
ports below 1024 without
`sysctl net.ipv4.ip_unprivileged_port_start=80`, or forward from high
ports.

If neither works (no port 80/443, no proxy with a certificate): options are
your institution's ACME service (Caddy's `acme_ca` and `acme_eab` options),
a DNS-01 challenge (needs a Caddy build with your DNS provider's plugin), or
a certificate file renewed by hand (`tls cert.pem key.pem` in the
Caddyfile).

## Getting the server image

Every release on the
[releases page](https://github.com/COO-Detectors/coo_dataserver/releases)
has the server image attached as `coo_dataserver-image-VERSION.tar.gz`
(about 115 MB), with a `.sha256` checksum. It's the same tested image that's
published to `ghcr.io/coo-detectors/coo_dataserver:VERSION`, under that
name, so `compose.yaml` finds it once it's loaded.

- **Release file (no login):** download it and run `docker load -i
  coo_dataserver-image-VERSION.tar.gz` (podman: `podman load -i ...`), or
  import it in Container Manager. To check the download first:
  `sha256sum -c coo_dataserver-image-VERSION.tar.gz.sha256`.
- **ghcr.io (needs a login):** our GitHub organization doesn't allow
  public packages, so pulling from ghcr.io needs a GitHub account with
  access and a classic personal access token with `read:packages`
  (`docker login ghcr.io`). Then `docker compose pull` works as usual.

Compose only pulls images it doesn't have, so with the image loaded,
`docker compose up -d` uses it. Without the ghcr.io login, don't run
`docker compose pull`: it tries to pull the server image too and fails.

## Synology DiskStation

The DiskStation runs the compose file in **Container Manager** (Docker),
and DSM's reverse proxy provides HTTPS with the NAS's own certificate. NAS
volumes are btrfs, so web copies share disk blocks with the datasets.

1. **Certificate.** Control Panel > Security > Certificate: make sure
   there's a valid certificate for the public name, e.g.
   `coo-nas.caltech.edu`. DSM's own Let's Encrypt option needs port 80
   open to the internet; otherwise import a certificate.
2. **Project folder.** In a shared folder, e.g.
   `/volume1/docker/coo_dataserver`, put `compose.yaml` and
   `server/Caddyfile.web` (in a folder `server`) from this repo, create `data/www` and `data/auth`, and add `.env`:
   ```
   ADMIN_KEY=ssh-ed25519 AAAA... you@laptop
   WEB_URL=https://coo-nas.caltech.edu:4443
   SSH_PORT=2222
   IMAGE_TAG=0.1.0-alpha.3
   ```
   For `IMAGE_TAG`, use the newest version on the releases page.
   If existing datasets are going to be brought in, put the project on the
   same volume as them (see
   [bringing in existing repositories](admin-guide.md#bringing-in-existing-repositories)).
3. **Load the server image.** Download
   `coo_dataserver-image-VERSION.tar.gz` from the release that matches
   `IMAGE_TAG`, then in Container Manager > Image > Import > Add from file,
   choose it. (Or over ssh: `sudo docker load -i FILE`.)
4. **Start it.** Container Manager > Project > Create: choose that folder
   and the existing `compose.yaml`. It uses the loaded server image, pulls
   rclone and Caddy from Docker Hub, and starts them. (Or over ssh: `sudo docker
   compose up -d` in that folder.)
5. **Reverse proxy.** Control Panel > Login Portal > Advanced > Reverse
   Proxy > Create:
   - Source: HTTPS, host `coo-nas.caltech.edu`, port 4443, HSTS on.
   - Destination: HTTP, `localhost`, port 8080.

   Then in Certificate > Settings, assign the certificate to this entry.
6. **Firewall and router.** Open 4443 (web) and the ssh port (2222) to the
   outside, and nothing else from this project.
7. **Check:** `ssh -p 2222 git@coo-nas.caltech.edu info` from your
   computer, then set your web password (`tdata web-password`) and open
   `https://coo-nas.caltech.edu:4443/`. Also check the headers, with the
   `curl` command [above](#https).

Users then run `tdata config server ssh://git@coo-nas.caltech.edu:2222`
(see the [user guide](user-guide.md)).

## Upgrading

New versions are on the
[releases page](https://github.com/COO-Detectors/coo_dataserver/releases).

1. Read the release notes.
2. Load the new release's image file ([as above](#getting-the-server-image)).
3. Change `IMAGE_TAG` in `.env` to the new version.
4. `docker compose up -d` (DiskStation: Project > Action > Build, or the
   same command over ssh). Also use the new release's `compose.yaml` and
   `server/Caddyfile.web` if they changed.
5. Check the version in the first log line: `docker compose logs gitolite`.

Each start re-runs `gitolite setup` and checks all web copies, so the first
start after an upgrade can take a little longer. Roll back by setting the
previous `IMAGE_TAG` (its image stays loaded unless you remove it).

The rclone version is pinned in `compose.yaml`; it changes with a new
`compose.yaml`, not with `IMAGE_TAG`.

## Backups

| Path | Back up? |
|---|---|
| `data/git` | **yes**: every dataset, all keys, rights and config |
| `data/auth` | yes: web passwords (users can also just set new ones) |
| `data/ssh` | yes: the host keys; without them users see a "host key changed" warning |
| `data/www` | no: rebuilt from `data/git` (`annex-checkout all --force`) |
| `data/caddy` | no: Caddy re-issues certificates |

On the DiskStation, btrfs snapshots of the project's shared folder
(Snapshot Replication) plus Hyper Backup to another machine cover this.
Checkouts on users' computers are deliberately not counted as copies, so
the server's `data/git` must be backed up.

## Not tested yet

- Container Manager on the DiskStation: its Docker version, ownership of
  `data/` under rootful Docker (set `GIT_UID`/`GIT_GID` if files should
  belong to a NAS user), and whether DSM's proxy needs longer timeouts for
  very large downloads.
- A real Let's Encrypt certificate with Caddy.
- `docker compose` itself: the tests use `podman-compose`.
