# Administrator guide

Looking after a running COO data server: users and keys, who may create and
update datasets, web access, existing repositories, and routine checks.
To install or upgrade the server, see the [deployment guide](deployment.md).
How the pieces fit together is in [implementation](implementation.md).

Almost everything is done **over ssh with your admin key**: nobody needs to
clone gitolite's admin repo for day-to-day work. The examples use

```bash
ssh -p 2222 git@coo-nas.caltech.edu COMMAND
```

written below as `ssh git@HOST COMMAND`. `ssh git@HOST help` lists the
commands you can run; most print their own help with `-h`.

The server's user management is [gitolite](https://gitolite.com/gitolite/).
This guide covers what we use; gitolite's documentation has the rest:
[user commands](https://gitolite.com/gitolite/user.html),
[wild repos and `perms`](https://gitolite.com/gitolite/wild.html),
[`ukm`](https://gitolite.com/gitolite/contrib/ukm.html),
[`sskm`](https://gitolite.com/gitolite/contrib/sskm.html),
[the config file](https://gitolite.com/gitolite/conf.html).

- [Who's who: roles and rights](#whos-who-roles-and-rights)
- [Users and keys](#users-and-keys)
- [Roles: creators and uploaders](#roles-creators-and-uploaders)
- [Rights on one dataset](#rights-on-one-dataset)
- [Web passwords](#web-passwords)
- [Copies and trust (full copies, DAQ machines)](#copies-and-trust-full-copies-daq-machines)
- [Removing data or a dataset](#removing-data-or-a-dataset)
- [Per-dataset settings (admin repo)](#per-dataset-settings-admin-repo)
- [HTTP-only folders](#http-only-folders)
- [Bringing in existing repositories](#bringing-in-existing-repositories)
- [The web copies](#the-web-copies)
- [Logs and troubleshooting](#logs-and-troubleshooting)

## Who's who: roles and rights

| Who | Can |
|---|---|
| anyone with a key | read (check out, pull) every dataset; set their own web password; add their own extra keys (`sskm`) |
| **creators** | also create new datasets; they own what they create |
| a dataset's **owner** (its creator) | push to it; let others push to it (`perms`) |
| **uploaders** | push to every dataset |
| **admins** | manage keys (`ukm`) and roles (`roles`), remove users (`remove-user`), and the admin repo |

The admin named at first start (`ADMIN_NAME`, default `admin`) is in both
roles. Admins are whoever can write to the admin repo; there is one admin
unless you add more there (see [per-dataset settings](#per-dataset-settings-admin-repo)).

## Users and keys

A user exists as soon as they have a key. Users send you their **public**
key (`id_ed25519.pub`) and the name they want.

**Admins: `ukm`**

```bash
cat alice.pub  | ssh git@HOST ukm add alice          # new user alice
cat laptop.pub | ssh git@HOST ukm add alice@laptop   # a second key for alice
ssh git@HOST ukm list
ssh git@HOST ukm del alice@laptop
```

**Removing a user:**

```bash
ssh git@HOST remove-user alice
```

This removes all their keys (also ones added with `sskm` and never
confirmed), their roles and their web password. It can be run again if it
stops halfway. Don't use `ukm del` for this: it leaves the rest in place.

Datasets they created stay, and still belong to that name, and so do rights
given with `perms`. So don't give the name to somebody else. If you made them
an admin, also take them out of `conf/gitolite.conf`.

**Users: `sskm`** (self-service: their own extra keys, once they have one
working key)

```bash
cat ~/.ssh/new.pub | ssh git@HOST sskm add @laptop   # with the key that already works
ssh -i ~/.ssh/new git@HOST sskm confirm-add @laptop  # then with the new key
ssh git@HOST sskm list
ssh git@HOST sskm del @laptop                        # then confirm-del from another key
```

**Key names are checked.** Every key is stored as `USER.pub` or
`USER@LABEL.pub`, with no folders (gitolite's `sskm` only works with that
layout).

- USER: lowercase letters, digits, `.` and `-`, e.g. `jsmith`.
- LABEL: lowercase letters, digits and `-`, e.g. `laptop`, `lab-pc2`.
- `ukm add` and `sskm` refuse other names. `ukm del` always works, so a
  badly named key can be removed.

Don't force-push the admin repo (`ukm`, `sskm` and `roles` commit to it
too). If two key or role changes run at the same moment, one may fail; run
it again.

## Roles: creators and uploaders

```bash
ssh git@HOST roles                          # who has which role (anyone can list)
ssh git@HOST roles add alice creators       # may create datasets
ssh git@HOST roles add carol uploaders      # may push to every dataset
ssh git@HOST roles del carol uploaders
```

- The user doesn't need a key yet; the role waits for them.
- Taking `creators` away doesn't affect datasets they already own.
- Names can be nested (`run1/calib`). Only the owner of `run1` can create
  datasets below it, and nobody can create `run1` while somebody else has a
  dataset below that name.
- `tdata list` and `tdata status` show users what they can do, and the
  `tdata` window greys out what they can't.

## Rights on one dataset

The owner of a dataset (its creator) can let others push to just that
dataset, without making them uploaders:

```bash
ssh git@HOST perms run42 + WRITERS bob      # bob may push to run42
ssh git@HOST perms run42 - WRITERS bob
ssh git@HOST perms -l run42                 # list
ssh git@HOST desc run42 "Cosmic run, Jan 2027"   # short description
```

Everyone with a key can read every dataset; there's no way to hide one
dataset from some users. (gitolite's `READERS` role is enabled, but the
catch-all read rule already covers everyone.)

## Web passwords

Each user sets their own web password, which is separate from their ssh
key: `tdata web-password` (or `ssh git@HOST htpasswd`). Their web login is
their user name. Users without a password have no web access.

Passwords are stored with bcrypt in `data/auth/htpasswd` on the server. To
take away someone's web access, delete their line from that file; rclone
notices the change. `remove-user` does this too; `ukm del` doesn't.

## Copies and trust (full copies, DAQ machines)

git-annex keeps track of which copies of a dataset hold which files, and
counts "trusted enough" copies before it lets anyone drop data. On this
server **only two kinds of copy count**:

- **the server itself**, which holds the master copy;
- **full copies** made deliberately with `tdata checkout NAME --full-copy
  LABEL`, e.g. on DAQ machines. They keep everything, report back to the
  server on every `tdata pull`, and are *semitrusted*: counted, but
  git-annex still checks they really have a file before relying on them.

Everything else is **untrusted**: ordinary `tdata checkout`s (which also
keep themselves out of the server's records), the original folder from
`tdata create`, and any clone made by hand. The server enforces this: when
a copy it has never heard of appears in a push, with no trust setting, the
server marks it untrusted (`UNTRUST_NEW_COPIES`, on by default; see the
[deployment guide](deployment.md#settings)).

A full copy needs **write access** to the dataset, since reporting back is
a push: make the DAQ account an uploader, or have the dataset's owner run
`perms NAME + WRITERS daq1`.

**Looking at and changing trust** is done with plain git-annex, from any
copy of the dataset with write access (e.g. a `tdata checkout` of your
own), then sent to the server:

```bash
git annex info --fast                      # lists trusted, semitrusted, untrusted copies
git annex whereis FILE                     # which copies hold FILE
git annex untrust "daq1 (full copy)"       # stop counting a copy
git annex semitrust "lab-pc (some clone)"  # count a copy made by hand
git annex dead "daq1 (full copy)"          # a retired or lost machine
git annex sync --only-annex --no-content origin   # send the change to the server
```

Copies are named by their description (or UUID, from `git annex info`).
Mark a retired DAQ machine `dead`, so git-annex stops expecting files there.

## Removing data or a dataset

**The server never loses content over ssh.** It's append-only:

- git-annex can add content to the server's datasets but not remove it, so
  `git annex drop --from origin` (and `move --from origin`) is refused for
  everyone, admins included;
- nobody can rewind or delete branches (no forced pushes);
- gitolite's `D` command (delete a repo) is turned off.

So removal is an admin job on the server itself, inside the container:

```bash
docker compose exec -u git gitolite bash
cd ~/repositories/run42.git
git annex drop --force --key=KEY   # remove one file's content (key from 'git annex lookupkey FILE')
```

To remove a whole dataset, move it out of `repositories/` (keep it a while,
or delete it once you're sure):

```bash
docker compose exec -u git gitolite mv /data/git/repositories/run42.git /data/git/removed-run42.git
```

Its web copy disappears at the next re-sync. Content dropped from the
server is gone unless a full copy, a backup, or the creator's original
still has it.

## Per-dataset settings (admin repo)

A few things need an edit to gitolite's config, which lives in the hidden
`gitolite-admin` repo. Only the admin can clone it:

```bash
git clone ssh://git@coo-nas.caltech.edu:2222/gitolite-admin
# edit conf/gitolite.conf, then:
git commit -am "Keep run42 off the web"
git push
```

Settings we support, as lines under a `repo` block:

```
repo run42
    config httpshare.enabled = false   # never publish run42 on the web side
repo beam/run7
    config httpshare.branch = calib    # publish this branch instead of the default
```

`SHARE_DEFAULT=false` on the server publishes nothing unless a repo has
`httpshare.enabled = true`.

Leave `conf/roles.conf` and `keydir/` to the `roles`, `ukm` and `sskm`
commands; never force-push. A push with a bad key name under `keydir/` is
refused.

**Adding another admin.** `ukm` and `roles` treat anyone who can write to
`gitolite-admin` as an admin. In `conf/gitolite.conf`, add them to the two
`RW+` lines under `repo gitolite-admin`:

```
repo gitolite-admin
    RW+                                          =   admin bob
    RW+     VREF/NAME/keydir/...  (unchanged)    =   admin bob
```

Also add them to `creators` and `uploaders` with `roles` if they should
have those rights too.

## HTTP-only folders

Plain data that isn't a dataset (photos, file dumps) can be published on
the web side as-is: copy it into a folder under `data/www` on the server,
e.g.

```bash
rsync -a run-photos/ server:/volume1/docker/coo_dataserver/data/www/run-photos/
```

It's served at `WEB_URL/run-photos/` with the same logins. `tdata list`
shows it as "web only", and anyone trying to clone or push to that name is
told to use the web address instead. The server never changes these
folders, and no dataset can be created with the same name or below it
(`run-photos/run1`). Delete the
folder to unpublish it. Links (symlinks) in these folders are followed, so
don't copy in folders from people you don't trust without checking for links.

## Bringing in existing repositories

Existing **bare** git-annex repositories become datasets with
`adopt-dataset`, which runs in the server container. Their history,
git-annex records and content are kept; nothing is copied over the network.
It works on a copy and only ever reads the original. If a check fails, it
deletes the copy and the server stays as it was.

<!-- TODO: not yet tried on the DiskStation. -->

**Make a backup on another machine or disk first**, and restore something
from it to see that it works. `adopt-dataset` isn't a backup: its copy is on
the same disks as the original, and usually shares disk blocks with it.

1. **Let the container see the originals**, read-only. Put
   [compose.adopt.yaml](../compose.adopt.yaml) next to `compose.yaml`, then
   (this restarts the server):
   ```bash
   ADOPT_FROM=/volume1/OLD docker compose -f compose.yaml -f compose.adopt.yaml up -d
   ```
   The folder is `/adopt` in the container.
2. **Make sure nobody uses the original** from here on. Changes made to it
   after the copy don't reach the server.
3. **Check** what would happen. This changes nothing, but doesn't check the
   files' content yet:
   ```bash
   docker compose exec gitolite adopt-dataset --dry-run --owner alice /adopt/run1.git run1
   ```
   `alice` is the gitolite user who will own the dataset (they need a key on
   the server), and the last word is the dataset's name. `--branch BRANCH`
   sets the default branch if the original's isn't the right one.
4. **Do it:** the same command without `--dry-run`. It reads everything
   several times, so big datasets take a while.
5. **Keep counting real backups.** Under `copies:` it lists the copies that
   git-annex knows of but nobody ever set a trust level for. The server marks
   them untrusted at the next push, as it does with every copy it wasn't told
   about (see [trust](#copies-and-trust-full-copies-daq-machines)). If one of them is
   a real, complete copy, say so:
   ```bash
   docker compose exec -u git gitolite bash
   cd ~/repositories/run1.git
   git annex semitrust "lab-pc (backup)"      # or its UUID
   ```
   This also works later, after it was marked untrusted.
6. **Try the dataset:** `tdata checkout`, and the web side.
7. **Make the original read-only and stop using it.** It has the same
   git-annex ID as the dataset, so git-annex can't tell the two apart, and
   its records go wrong if both are used. Delete it only when the server's
   `data/git` is backed up elsewhere.
8. When all are done, take the folder away again: `docker compose up -d`.

Start with one small, unimportant dataset.

What it checks: the name and owner (the same rules as for new datasets),
that the original is complete by itself and not already on the server, free
space, that the copy is identical, the history (`git fsck`) and every file's
content (`git annex fsck`, which must report success for each one).

What it says:

- **`copy:`** either the copy shares disk blocks with the original, or it's a
  full copy and takes that much space. Sharing needs btrfs or XFS with both
  on the same volume. On some systems it doesn't work through the `/adopt`
  mount; then make the copy on the host, and give that to `adopt-dataset`
  without `compose.adopt.yaml`:
  ```bash
  mkdir -p data/incoming
  cp -a --reflink=always /volume1/OLD/run1.git data/incoming/
  docker compose exec gitolite adopt-dataset --owner alice /data/incoming/run1.git run1
  ```
  It then compares with your copy, not with the original. Delete
  `data/incoming/run1.git` afterwards. This is also the way if SELinux stops
  the container from reading `/adopt`.
- **`the original doesn't have the content of N file(s)`:** a note. Those files
  weren't complete before either; look for them in other copies.
- **`damaged content`:** the named files don't match their checksums. Repair
  the original from another copy first.
- **`didn't check N file content(s)`:** `git annex fsck` stopped early, couldn't
  read the files, or doesn't know them. What it said is shown below that; if
  that doesn't help, run `git annex fsck` in a copy of the original.
- **`settings:`** git settings of the original that aren't used, such as its
  remotes. They're kept in the dataset's `config-before-adoption`. If
  `httpshare.enabled` is among them, the dataset will be on the web side
  unless you turn that off in `gitolite.conf` *before* adopting it.
- **`hooks:`** the original's own hooks aren't used. They're kept in the
  dataset's `hooks-before-adoption/`.

If it's killed, a leftover copy may stay in `data/git/.adopt/`; delete that
folder when no `adopt-dataset` is running.

Afterwards it behaves like any other dataset. One difference: it lacks the
`.gitattributes` that `tdata create` writes. Without `* -text` in it,
Windows users' updates may change line endings in small text files; an
uploader can add the file from `tdata create` with a normal `tdata update`.

## The web copies

The server keeps a plain copy of every dataset in `data/www` for the web
side and refreshes it after every push, on a timer (`RESYNC_INTERVAL`,
default 10 minutes, for changes no hook saw), and at start. It's never
edited by hand. To force a full refresh (e.g. after restoring a backup):

```bash
docker compose exec -u git gitolite annex-checkout all --force
```

(`podman-compose` works the same.) Progress and errors go to
`data/git/.annex-checkout/log`.

## Logs and troubleshooting

| Where | What |
|---|---|
| `docker compose logs gitolite` | start-up, sshd |
| `data/git/.gitolite/logs/` | every gitolite command and push, with user names |
| `data/git/.annex-checkout/log` | web copy refreshes |
| `docker compose logs webdav` | web requests and login failures |

Common problems:

- **A user gets `Permission denied (publickey)`.** Their computer didn't
  offer a key that the server knows.
  1. Run `ssh git@HOST ukm list`. If they aren't in it, add their key.
  2. Ask them for the fingerprint of the key they're using, and compare it
     with the one in the list:
     ```bash
     ssh-keygen -lf ~/.ssh/id_ed25519.pub
     ```
     If it's different, they sent you another key. Add this one too, with a
     label (`ukm add alice@laptop`).
  3. If it's the same, their ssh isn't offering that key. In the output of
     `ssh -v -p 2222 git@HOST info`, the lines `Offering public key` show
     which ones it tries. Usually the key isn't in the agent, or has an
     unusual file name (then `ssh -i FILE`, or `IdentityFile` in
     `~/.ssh/config`).
  4. If that command works but `tdata` is refused, git is using another ssh.
     That's common on Windows: see
     [first-time setup](user-guide.md#5-first-time-setup) in the user guide.
- **A user logs in under the wrong name.** `ssh -p 2222 git@HOST info`
  greets them by the name their key belongs to.
- **A dataset isn't on the web.** Check the annex-checkout log, and whether
  `httpshare.enabled = false` is set for it. A brand-new dataset appears
  within seconds of the push.
- **A file 404s on the web.** Its content hasn't reached the server (sent
  with plain git but not `git annex copy`). `tdata update` always sends
  content first.
- **Backups:** back up `data/git` and `data/auth` (and `data/ssh`, so
  clients don't see a changed host key). `data/www` can always be rebuilt.
