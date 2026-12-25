# coo_dataserver

[![tests](https://github.com/COO-Detectors/coo_dataserver/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/COO-Detectors/coo_dataserver/actions/workflows/tests.yml)
[![release](https://img.shields.io/github/v/release/COO-Detectors/coo_dataserver?include_prereleases&sort=semver)](https://github.com/COO-Detectors/coo_dataserver/releases)
[![server image](https://img.shields.io/badge/image-ghcr.io%2Fcoo--detectors%2Fcoo__dataserver-blue?logo=docker)](https://github.com/orgs/COO-Detectors/packages/container/package/coo_dataserver)
[![python](https://img.shields.io/badge/python-3.13%20%7C%203.14-blue?logo=python&logoColor=white)](client/pyproject.toml)

A small server for the COO detector test data, plus a simple client for
people who don't know git-annex.

Test data lives in **datasets**: git-annex repositories, so every version of
every file is kept and big files are only downloaded when needed. The server
holds the master copy of each dataset. People get and update data with
**`tdata`**, a small command-line tool and window for Windows, macOS and
Linux that runs git and git-annex for them. Everyone with an account can
also browse and download the latest data in a web browser or as a
read-only network drive.

It's a simpler take on what [DataLad](https://www.datalad.org/) does, built
from standard parts:

- **[gitolite](https://gitolite.com/gitolite/)** for ssh access, users and
  permissions;
- **[git-annex](https://git-annex.branchable.com/)** for the large files;
- **[rclone](https://rclone.org/)** to serve a plain copy of every dataset
  over HTTPS (browser and WebDAV), with a login;
- a Docker/podman image and compose file to run it all.

```
tdata / git-annex ──ssh──▶ gitolite ──▶ datasets (bare git-annex repos)
                                             │ hooks keep a plain copy
browser / network drive ──HTTPS──▶ rclone ──▶ web copy of every dataset
```

## Documentation

| If you want to... | Read |
|---|---|
| use the data: install `tdata`, check out, update, web access | [User guide](docs/user-guide.md) |
| add users, give rights, manage datasets on a running server | [Administrator guide](docs/admin-guide.md) |
| install or upgrade the server (including on the Synology DiskStation) | [Deployment guide](docs/deployment.md) |
| understand how it works inside | [Implementation](docs/implementation.md) |
| change the code, run the tests, make a release | [Development](docs/development.md) |

## Status

Early: pre-releases only so far (see
[releases](https://github.com/COO-Detectors/coo_dataserver/releases)). Tested end to end on Linux (rootless
podman) and with Windows 11 clients; not yet run on the DiskStation or on a
Mac. See [Development](docs/development.md#status) for details.
