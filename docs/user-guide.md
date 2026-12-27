# COO test data: user guide

<!-- DRAFT. Notes for the editor are in HTML comments like this one; they
     don't show when the page is rendered. Search for "TODO". -->

This guide is for people who use the COO detector test data: download it,
keep it up to date, and (if you're allowed) add new data. You don't need to
know git or git-annex. The `tdata` tool runs them for you. If you do know
git-annex, [section 11](#11-doing-it-with-git-and-git-annex-directly) lists
what each `tdata` command runs, so you can work without it.

Looking after the server or its users? See the
[administrator guide](admin-guide.md) instead.

Server: **coo-nas.caltech.edu**
- data access (`tdata`, ssh): port **2222**
- web access (browser, network drive): **https://coo-nas.caltech.edu:4443/**

<!-- TODO: confirm the final ports once the DiskStation is set up. -->

Questions, access requests: **TODO: contact name / email / channel**

---

## 1. How it works, in one minute

- Data is organised in **datasets**, e.g. `run42-cosmics`. Each dataset is
  a folder of files with a history: every update is kept, so you can always
  see what changed and get back older versions.
- The **server keeps the master copy** of every dataset. Your copy (a
  "checkout") is a working copy for you to read and analyse. It's treated as
  throwaway: delete it whenever you like
  ([how](#deleting-a-checkout)), and nobody relies on it as a backup.
- **Big files** (over 64 kB) are stored specially so they're only downloaded
  when you need them. Small files (notes, configs, scripts) are kept like
  normal text files. You don't have to do anything about this; `tdata`
  handles it.
- Everyone with an account can **read** every dataset. Only some people can
  **create** new datasets or **send updates**; ask if you need to (section 4).
- You can also just **browse and download** files in a web browser, or
  connect the data as a **read-only network drive**, without installing
  anything (section 8).

## 2. Install

You need four things: **Python 3.13 or newer**, **git**, **git-annex** and
the **tdata** tool itself. Pick your system below.

### Windows

1. **Git for Windows**: install from <https://git-scm.com/download/win>
   with the default options.
2. **git-annex**: install the Windows version from
   <https://git-annex.branchable.com/install/Windows/>. It needs Git for
   Windows to be installed first.
   <!-- TODO: write down exactly which installer we recommend; on our test
        machine git-annex ended up in %USERPROFILE%\.local\bin. -->
3. **Python 3.13**: install from <https://www.python.org/downloads/>. In the
   installer, tick **"Add python.exe to PATH"**, and keep "tcl/tk and IDLE"
   ticked (the tdata window needs it).
4. **tdata**: open PowerShell and run:
   ```
   py -m pip install "git+https://github.com/COO-Detectors/coo_dataserver.git#subdirectory=client"
   ```

Check it worked: `tdata --version` should print a version number. If
PowerShell says `tdata` is not recognised, pip installed it into a folder
that isn't on your PATH; pip prints a warning with that folder's name.
Add it to PATH, or run `py -m tdata` instead of `tdata`.

If you already use conda or mamba, a separate environment works too:
`mamba create -n tdata -c conda-forge python=3.13`, then run the pip
command above with that environment's Python.

### macOS

With [Homebrew](https://brew.sh):

```bash
brew install git git-annex python@3.13 python-tk@3.13 pipx
pipx install "git+https://github.com/COO-Detectors/coo_dataserver.git#subdirectory=client"
```

<!-- TODO: not yet tested on a Mac. -->

### Linux

Install `git`, `git-annex` and Python 3.13+ from your distribution
(Fedora: `sudo dnf install git git-annex python3 python3-tkinter pipx`;
Debian/Ubuntu: `sudo apt install git git-annex python3 python3-tk pipx`).
Then:

```bash
pipx install "git+https://github.com/COO-Detectors/coo_dataserver.git#subdirectory=client"
```

### Updating tdata later

Run the same install command again with `--upgrade` added after `install`
(pip), or `pipx upgrade coo-tdata` (pipx).

## 3. Get an account

You log in with an **ssh key**: a pair of files on your computer, one
private (never share it) and one public (safe to send).

1. Make a key, if you don't have one. In a terminal (PowerShell on
   Windows):
   ```
   ssh-keygen -t ed25519
   ```
   Press Enter to accept the file name. Choose a passphrase (recommended).
2. Send the **public** half, the file ending in **`.pub`**
   (`~/.ssh/id_ed25519.pub`; on Windows
   `C:\Users\YOU\.ssh\id_ed25519.pub`), to the data admin, with the user
   name you'd like (lowercase letters, digits, `-` or `.`, e.g. `jsmith`).
3. The admin adds you and tells you when it's done.

**A second computer?** Once you have access from one computer, you can add
the key from another one yourself:

```bash
# on the computer that already works, with the new computer's .pub file:
ssh -p 2222 git@coo-nas.caltech.edu sskm add @laptop < laptop.pub
# then on the new computer:
ssh -p 2222 git@coo-nas.caltech.edu sskm confirm-add @laptop
```

In **PowerShell**, `<` and a plain `@laptop` don't work. Use:

```powershell
cmd /c "ssh -p 2222 git@coo-nas.caltech.edu sskm add @laptop < laptop.pub"
ssh -p 2222 git@coo-nas.caltech.edu sskm confirm-add '@laptop'
```

The label after `@` is any short name of your choice (lowercase letters,
digits and `-` only).

## 4. What you're allowed to do

| You are... | You can |
|---|---|
| any user | list, check out and pull every dataset; download over the web |
| a **creator** | also create new datasets (and update the ones you created) |
| an **uploader** | also send updates to every dataset |

The owner of a dataset can also let you update just that one dataset.

`tdata list` shows what you can do. To become a creator or uploader, ask
the data admin. `tdata` tells you when you try something you're not
allowed to, before it changes anything.

## 5. First-time setup

Once, on each computer:

```bash
git config --global user.name "Your Name"
git config --global user.email "you@caltech.edu"
tdata config server ssh://git@coo-nas.caltech.edu:2222
tdata list
```

`tdata list` should greet you by your user name and list the datasets.
The first time, ssh asks whether to trust the server's key; answer `yes`.
<!-- TODO: publish the server's host key fingerprint here so people can
     check it. -->

**If your key has a passphrase**, load it into the ssh agent first, so
`tdata` doesn't have to ask for it again and again (the window can't ask
at all):

- macOS / Linux: `ssh-add` (once per login).
- Windows: once per computer, as below. Windows then remembers the key, also
  after a restart.

**Windows: loading your key**

1. Turn on Windows' ssh agent. Open PowerShell **as administrator**
   (right-click it in the Start menu) and run:
   ```powershell
   Set-Service ssh-agent -StartupType Automatic
   Start-Service ssh-agent
   ```
2. In a normal PowerShell window, load your key and type its passphrase:
   ```powershell
   ssh-add
   ```
3. Git for Windows comes with its own ssh, which can't use that agent. Tell
   git to use Windows' ssh instead (with `/`, not `\`):
   ```powershell
   git config --global core.sshCommand C:/Windows/System32/OpenSSH/ssh.exe
   ```
4. Check: `ssh-add -l` lists your key, and `tdata list` doesn't ask for a
   passphrase.

If you aren't an administrator on that computer, ask whoever is to do step 1.
Step 3 applies to everything you use git for. If you use `git annex` without
`tdata`, see the start of [section 11](#11-doing-it-with-git-and-git-annex-directly).
<!-- TODO: steps not yet tried from start to finish on a new Windows
     computer. -->

## 6. Everyday use: the command line

Work inside a folder of your choice. Replace `run42-cosmics` with a real
dataset name from `tdata list`.

**Get a dataset** (downloads everything):

```bash
tdata checkout run42-cosmics
```

Before downloading, `tdata` says how much data that is and asks:

```
This will download 1.2 TB in 3456 files into /home/you/run42-cosmics.
Continue? [yes / no = file names only / always = yes, don't ask again]
```

- **yes**: download everything.
- **no**: keep only the file names; fetch what you need with `tdata get`.
- **always**: download, and never ask again on this computer (undo with
  `git config --global --unset tdata.askbeforedownload`).

`--yes` skips the question for one checkout. In scripts (no terminal) it
never asks; it just prints the size. The window asks the same question.

Large dataset, and you only need some files? Get just the names first, then
the files you want:

```bash
tdata checkout run42-cosmics --no-data
cd run42-cosmics
tdata get calibration/ run-0001.root
```

**Get the latest changes** (from inside the dataset folder):

```bash
tdata pull
```

`pull` never commits or sends your own changes. If you changed a file that
also changed on the server, it stops and leaves your version as it is. Copy
your version to somewhere outside the dataset, undo the change here with
`git checkout -- FILE`, and pull again.

**See what's going on**: local changes, changes not sent yet, files not downloaded, and whether
you can send updates:

```bash
tdata status
```

**Free up space**. The server keeps its copy, so you can get it back later
with `tdata get`:

```bash
tdata drop big-file.root
```

File names for `get` and `drop` count from the folder you're in: `tdata drop .`
in a subfolder drops only that subfolder's files.

Dropped files stay dropped: `tdata pull` skips them, also when they change on
the server, until you `tdata get` them again. New files are still downloaded.
In a full copy, `pull` downloads everything again.

**Send your changes** (needs uploader rights, or your own dataset). Add,
change or delete files in the folder as usual, then:

```bash
tdata update -m "Add calibration for run 42"
```

The message says what you changed; everyone sees it in the history.

**Create a new dataset** from a folder of files (needs creator rights):

```bash
tdata create run43-beamtest ./folder-with-the-files -m "Beam test, 2027-01-10"
```

> **On macOS and Linux, this changes the folder you publish.** Its big files
> become read-only links to a store inside the folder (`.git/annex`). You can
> still open and read them, but a program that writes to them will fail, and
> moving one out of the folder moves only the link. Don't run it on a
> folder that's still being written to: wait until the run is finished, or
> publish a copy.

If it's interrupted (network down, laptop closed, Ctrl-C), run the same
command again: it continues where it stopped and doesn't upload files twice.
`tdata status` in the folder tells you if it isn't finished.

If the folder already has a `.gitattributes`, `create` adds its own rules to
it: files are stored byte for byte, and big ones go into git-annex. Your own
`annex.largefiles` rules in it still count; its line-ending rules don't.

Dataset names: letters, digits, `-`, `_`, `.`, and `/` for sub-folders
(e.g. `beamtest/run43`). Choose carefully; names can't easily be changed.
<!-- TODO: agree a naming convention? -->

Every command also works from outside the dataset folder with
`-C FOLDER`, e.g. `tdata -C run42-cosmics pull`.

### Full copies (e.g. DAQ machines)

An ordinary checkout is a throwaway copy that git-annex never counts as a
backup. A machine that should keep **everything** and **count as a copy**,
such as a DAQ machine, uses a full copy instead:

```bash
tdata checkout run42-cosmics --full-copy daq1
```

`daq1` is a short name for this copy, shown when anyone asks where data is
stored. A full copy:

- downloads everything, and `tdata pull` keeps downloading all new data;
- tells the server what it holds, every time it pulls;
- counts as a backup, so git-annex knows the data exists in two places.

It needs write access to the dataset (uploader, or added by the dataset's
owner), because reporting back means sending updates to the server. Keep
it current with a scheduled `tdata -C /path/to/run42-cosmics pull` (cron
on Linux and macOS, Task Scheduler on Windows). `tdata status` shows
whether a folder is a full copy. If the machine is retired, ask the admin
to mark the copy as gone.

### Deleting a checkout

First run `tdata status` in it, and send anything you want to keep: changes
you haven't sent are lost. Then, on macOS and Linux:

```bash
chmod -R u+w run42-cosmics && rm -rf run42-cosmics
```

The `chmod` is needed because the downloaded data is write-protected; without
it `rm` says "Permission denied". On Windows, delete the folder as usual.
To delete only the data and keep the file names, use `tdata drop .` instead.

Before deleting a **full copy**, tell the admin, because the server counts it
as a backup.

### Good to know

- **On macOS and Linux, big files are read-only.** That protects the data
  from accidental changes. To edit one, run `git annex unlock FILE` first;
  `tdata update` sends the change as usual.
- **On Windows, files are normal files.** git-annex works a little
  differently there, but `tdata` takes care of it.
- **Text files are kept exactly as they are**, byte for byte, on every
  system. Windows doesn't convert line endings in datasets.
- **On Windows, each download or upload takes 10 to 30 seconds to get
  going**, even for small files. That's a known git-annex limitation on
  Windows, not a problem with your connection.
- **Your checkout is not a backup.** The server holds the master copy.
  Don't keep the only copy of new data in a checkout: send it with
  `tdata update` (or `tdata create`) first.

## 7. Everyday use: the window

Run `tdata-gui` (or `py -m tdata gui` on Windows if `tdata-gui` isn't on
your PATH). The window has the same actions as the command line:

1. **Server**: filled in from `tdata config server`; change it and press
   Save if needed.
2. **Dataset name** and **Folder**: what to work on, and where.
3. Buttons: **Create**, **Checkout**, **Pull**, **Update**, **Status**,
   **List**, and **Web password...** (section 8).

**Create** publishes everything in **Folder**. It first shows the folder,
the number of files and their size, and asks; check that it's the right one.

Buttons you're not allowed to use are greyed out, with the reason shown
underneath. Progress and messages appear in the log area. The window can't
ask for an ssh passphrase, so load your key into the agent first (section
5).

<!-- TODO: add a screenshot. -->

## 8. Web access: browser and network drive

Everyone with an account can browse and download every dataset at
**https://coo-nas.caltech.edu:4443/**. It's read-only.

**Set your web password first.** It's separate from your ssh key, and you
set it yourself:

```bash
tdata web-password
```

(or the **Web password...** button in the window). Your web login is your
user name, which `tdata web-password` shows. Use at least 10 characters.
Run it again any time to change the password.

Then:

- **Browser**: open the address, log in, click through folders, click a
  file to download it.
- **Command line / scripts**:
  `curl -u YOURNAME -O https://coo-nas.caltech.edu:4443/run42-cosmics/file.root`
  (asks for the password).
- **Network drive** (read-only):
  - macOS Finder: Go > Connect to Server, `https://coo-nas.caltech.edu:4443/`
  - Linux file managers: `davs://coo-nas.caltech.edu:4443/`
  - Windows Explorer: Map network drive,
    `https://coo-nas.caltech.edu:4443/`. Explorer refuses files over about
    50 MB by default, which rules out many data files. Use
    [WinSCP](https://winscp.net), [Cyberduck](https://cyberduck.io) or
    [rclone](https://rclone.org) instead (protocol "WebDAV", with TLS/HTTPS).

Links (symlinks) you add to a dataset show up on the web only if they point
to another file or folder in the same dataset, with a relative path.

The web shows the latest version of each dataset. For older versions, or to
send updates, use `tdata`.

### Web-only folders

Some data (e.g. photos, plain file dumps) is published on the web only and
isn't a dataset. `tdata list` shows these as **web only**, with their
address. `tdata checkout` on one of them tells you to use the web address
instead.

## 9. When something goes wrong

| Message | What to do |
|---|---|
| `Permission denied (publickey)` | The server doesn't know your key, or ssh isn't using it. Run `ssh -p 2222 git@coo-nas.caltech.edu info`. **If that greets you by name**, your key is fine but `tdata` can't use it: load it into the agent, and on Windows also do step 3 there (section 5). **If it's refused too**, check that the admin has added you, then send them the output of `ssh-keygen -lf` followed by the path of your `.pub` file. |
| `Host key verification failed` | This computer hasn't connected to the server before, and the window can't ask about it. Run `tdata list` once in a terminal and answer `yes`. If it worked before, ask the admin. |
| `You have local changes` (from `pull`) | Files you changed also changed on the server. See `tdata pull` in section 6. |
| `these files changed both here and on the server` | Somebody else changed the same small file. Nothing was sent and your version is still here; the message lists the commands that combine the two. |
| `a big file changed on both sides` | Nothing is lost: each version was kept, as `NAME.variant-XXXX`. Keep the one you want under the old name (`git mv`), delete the other, and run `tdata update`. |
| `changes somebody sent with git-annex are waiting` | Somebody who uses git-annex directly changed the same small file as another user. You can carry on; their changes appear once they have merged them (section 11). |
| `no server configured` | Run `tdata config server ssh://git@coo-nas.caltech.edu:2222`. |
| `tell git who you are first` | Run the two `git config --global` commands in section 5. |
| `git-annex is not installed` | Install it (section 2), then open a new terminal. |
| `there already is a dataset ...` (from `create`) | The name is taken. Choose another, or use `tdata checkout` and `tdata update` to change that dataset. |
| `The dataset isn't complete yet` (from `create`) | It stopped part-way; the lines above say why. Fix that, then run the same `tdata create` again. |
| `these subfolders are git repositories ...` (from `create` or `update`) | git can't store one repository's files inside another, so they wouldn't be sent. Move the subfolder out (and publish it as its own dataset if you like), or add it to `.gitignore` to leave it out. If it's only downloaded code whose history you don't need, you can delete its `.git` folder instead. **Never do that to a dataset**: its big files are stored in there. |
| `... may not create datasets` | You're not a creator; ask the admin (section 4). |
| `... can only read DATASET` | You can't send updates to that dataset; ask the admin or the dataset's owner. Your changes are still in your folder, untouched. |
| `autocreate denied` or `DENIED by existence` | There's no dataset with that name. Check the spelling with `tdata list`. |
| `... is served over HTTPS only` | It's a web-only folder; use the address shown. |
| `nothing to commit` | `tdata update`/`create` found no changed files. |
| Web asks for a password again and again | Set or reset it with `tdata web-password`. The login is your tdata user name, not your Caltech login. |
| The window's buttons are all greyed out while nothing happens | Wait: an action is still running (see the log). |

Still stuck? Send the admin the command you ran and its full output.
**Never send your private key or your password.**

## 10. Cheat sheet

```bash
tdata list                               # what's there, what you can do
tdata checkout NAME [--no-data]          # get a dataset (asks before a big download)
tdata checkout NAME --full-copy LABEL    # a counted full copy (DAQ machines)
tdata pull                               # get the latest changes
tdata status                             # local changes, missing files, your access
tdata get FILE...   /   tdata drop FILE...
tdata update -m "what changed"           # send changes (uploaders)
tdata create NAME FOLDER -m "what it is" # new dataset (creators)
tdata web-password                       # set/change your web password
tdata-gui                                # the window
```

## 11. Doing it with git and git-annex directly

`tdata` only runs ordinary git, git-annex and ssh commands; anything it
does you can do by hand. The lines below are what each command runs (with
`HOST` = `coo-nas.caltech.edu`, `URL` = `ssh://git@HOST:2222/NAME`).

If you set `GIT_SSH_COMMAND` (e.g. to pick a key), also set
`GIT_ANNEX_USE_GIT_SSH=1`, or git-annex ignores it. It always ignores git's
`core.sshCommand` setting, so if you use that (as in section 5 for Windows),
set both variables to the same ssh:

```powershell
$env:GIT_SSH_COMMAND = "C:/Windows/System32/OpenSSH/ssh.exe"
$env:GIT_ANNEX_USE_GIT_SSH = "1"
```

`tdata` does all this for you.

**`tdata list`**: what you can read (R) and write (W), and web-only folders

```bash
ssh -p 2222 git@HOST info
ssh -p 2222 git@HOST web-only
```

**`tdata checkout NAME`**

```bash
git clone URL NAME && cd NAME
git config annex.private true        # before init: the server never records this copy
git annex init --no-autoenable      # don't switch on special remotes it asks for
git annex untrust here               # never counted as a backup
git annex wanted . anything          # 'pull' fetches everything from now on
git annex get --from origin .
```

Keep the `--no-autoenable`: without it, a dataset can make git-annex switch on
special remotes, and the programs they use, on your computer. If you clone by
hand, run this `init` before any other `git annex` command.

With `--no-data`: `git annex wanted . present` instead, and no `get`.

Before the `get`, the download size comes from the sizes recorded in
git-annex's keys, so nothing is downloaded to measure it:

```bash
git annex find --not --in=here --format='${bytesize}\n' .   # add these up
```

**`tdata checkout NAME --full-copy LABEL`**

```bash
git clone URL NAME && cd NAME
git annex init --no-autoenable "LABEL (full copy)"
git annex semitrust here             # counted; set before the server hears of it
git annex group here backup          # git-annex's standard "keep everything" group
git annex wanted here standard
git config tdata.fullcopy true       # so 'tdata pull' reports back
git annex get --from origin .
git annex sync --only-annex --no-content origin   # tell the server
```

Its `tdata pull` adds that last `sync` after the `get`.

**`tdata pull`**

```bash
git annex sync --no-commit --no-push --no-content origin
git annex get --auto --from origin .
```

`tdata` first looks for small files that changed on both sides, with a trial
merge that touches nothing, and stops if there are any:

```bash
git fetch origin
git merge-tree --write-tree --name-only HEAD origin/main
```

On Windows, use `tdata pull` for this. If the `sync` stops there because your
edits are in the way, git-annex doesn't try those changes again later, and
your copy stays out of date without saying so. `tdata` prevents that.

**`tdata get FILE...`** and **`tdata drop FILE...`**

```bash
git annex get --from origin FILE...
git annex drop FILE...               # refused unless the server has a copy
```

`tdata drop` also notes the files in `.git/tdata-dropped.json`, and `tdata
pull` leaves those out. By hand, `git annex get --auto` would download them
again, so name the files or folders you want instead. A file you dropped with
plain `git annex drop` isn't noted; run `tdata drop` on it too.

**`tdata update -m "message"`**

```bash
git annex add .                      # big files into git-annex (by .gitattributes)
git add -A .                         # small files and deletions
git commit -m "message"
git annex sync --no-push --no-content origin    # the server's changes, as in pull
git annex copy --to origin .                    # content first...
git annex sync --no-pull --no-content origin    # ...then the history
```

A plain `git annex sync` does all of this in one go and works too. But if the
same small file changed on both sides, it stops at the conflict **and** puts
your version on the server as `synced/main`. Others who use `git annex sync`
then get the same conflict until you resolve it. Copy your version to
somewhere outside the dataset, then:

```bash
git checkout origin/main -- FILE     # take the server's version (git rm FILE if deleted there)
git commit -m "take the server's version"
git annex sync --no-content origin
```

Now make your changes to that version, commit, and sync again. (On Windows,
editing the file and committing isn't enough.) People using `tdata` aren't
held up; `tdata` leaves such changes out until they're merged.

Commit before you sync: `git annex sync` commits whatever you haven't, with a
message that contains your user name, computer name and folder, and that ends
up on the server.

**`tdata create NAME FOLDER -m "message"`**

```bash
cd FOLDER
git init -b main
git annex init --no-autoenable "YOURNAME's original copy"
git annex wanted . anything
printf '* -text\n* annex.largefiles=largerthan=64kb\n.gitattributes annex.largefiles=nothing\n' > .gitattributes
git annex add . && git add -A . && git commit -m "message"
git remote add origin URL
git push -u origin main git-annex    # creates the dataset on the server
git annex copy --to origin .
git annex sync --no-content origin
git annex adjust --unlock            # Windows only
```

`tdata` first checks that the name is free (`ssh -p 2222 git@HOST info`), and
that no subfolder is a git repository itself: git would add only a pointer to
it, not its files. `tdata update` checks that too. If
the folder has a `.gitattributes`, don't overwrite it: put the
`* annex.largefiles=...` line at its top and the other two at its end. To
continue after an interruption, repeat the commands from the one that failed.

**`tdata status`**

```bash
git status --short                   # local changes
git log origin/main..HEAD            # committed here, not sent yet
git annex find --not --in=here       # files not downloaded
ssh -p 2222 git@HOST info            # your access
```

**`tdata web-password`**

```bash
ssh -p 2222 git@HOST htpasswd        # shows the password as you type
```

Things to keep in mind if you work by hand:

- **Send content before (or with) the history.** Pushing only with git
  leaves files on the server that have no content yet; they show as broken
  links on the web until `git annex copy --to origin` sends them.
- **Copies made by hand aren't counted.** The server marks any copy it
  hasn't been told to trust as untrusted the first time it hears of it.
  Still set `annex.private` and `untrust` in a throwaway checkout, so it
  doesn't clutter the dataset's records at all.
- **Nothing can be removed from the server over ssh**: `git annex drop
  --from origin` is refused, and so is a forced push. Ask the admin if
  something really has to go.
- **New datasets use the branch `main`.** Older ones may use `master`;
  `git clone` checks out the dataset's default branch.

