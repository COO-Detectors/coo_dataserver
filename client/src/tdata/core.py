"""Core operations: run git and git-annex in the right order.

Shared by the command line (tdata.cli) and the window (tdata.gui).
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

# Files above this size go into the annex; smaller ones (configs, notes,
# scripts) are stored in git and can be diffed. Written to .gitattributes
# when a dataset is created, so every clone uses the same rule.
LARGEFILES = "largerthan=64kb"
DEFAULT_PREFIX = ""   # e.g. "data/" to keep datasets in one folder
# Branch for new datasets. Existing ones may use another name (older
# datasets use master); checkout follows whatever the server's HEAD names.
BRANCH = "main"


# git config (--global) that turns off the question before a download;
# set by answering "always".
ASK_KEY = "tdata.askbeforedownload"
# git config (in the dataset) marking a full copy: 'pull' reports back.
FULL_COPY_KEY = "tdata.fullcopy"
# git config (in the dataset) set while 'create' is running. Still there
# afterwards: it was interrupted, and running it again continues.
CREATING_KEY = "tdata.creating"
# File in the dataset's .git folder listing what 'drop' removed here, so
# that 'pull' doesn't download it again.
DROPPED_FILE = "tdata-dropped.json"
# Where symlinks don't work (Windows), git-annex checks out a branch of its
# own, e.g. adjusted/main(unlocked): one commit of its own on top of main.
ADJUSTED = re.compile(r"adjusted/(.+)\(\w+\)")
ADJUSTED_COMMIT = "git-annex adjusted branch"

# The rules 'create' puts in .gitattributes. -text: store every file byte
# for byte. Without it, Git for Windows (core.autocrlf=true) turns LF into
# CRLF in small files kept in git, so copies differ between systems.
ATTR_BYTES = "* -text"
ATTR_SIZE = f"* annex.largefiles={LARGEFILES}"
ATTR_SELF = ".gitattributes annex.largefiles=nothing"


# How every 'git annex init' starts. A dataset can ask git-annex to switch on
# special remotes, and with them programs, on each computer that checks it
# out; --no-autoenable (git-annex 10.20220624 or newer) says no.
ANNEX_INIT = ("init", "-q", "--no-autoenable")


# Names that mean just themselves between double quotes in sh, cmd and
# PowerShell, and to git. Others don't go in commands we tell people to paste:
# file names come from anybody who can write to the dataset.
SAFE_NAME = re.compile(r"[\w./][\w ./,+=@()-]*")


def printable(name):
    """A file name to show, without characters that act on the terminal."""
    return "".join(c if c.isprintable() else
                   c.encode("unicode_escape", "surrogatepass").decode()
                   for c in name)


class TdataError(Exception):
    pass


def with_our_attributes(old):
    """Contents for .gitattributes (bytes) with our rules added to old.

    Later lines win: our size rule goes first, so the folder's own
    annex.largefiles rules still count, and "* -text" goes last, so nothing
    before it (often "* text=auto") can change line endings.
    """
    old = old.removeprefix(b"\xef\xbb\xbf")       # only valid at the start
    size, exact, own = (x.encode() for x in (ATTR_SIZE, ATTR_BYTES, ATTR_SELF))
    have = [x.strip() for x in old.splitlines()]
    if all(x in have for x in (size, exact, own)):
        return old
    if not old.strip():
        return b"\n".join((exact, size, own, b""))
    if not old.endswith(b"\n"):
        old += b"\n"
    return size + b"\n" + old + exact + b"\n" + own + b"\n"


def human_size(n):
    """Bytes as text, decimal units like git-annex: 1234567 -> '1.2 MB'."""
    if n < 1000:
        return f"{n} bytes"
    for unit in ("kB", "MB", "GB", "TB", "PB"):
        n /= 1000
        if n < 1000 or unit == "PB":
            return f"{n:.1f} {unit}"


def folder_size(d):
    """(bytes, files) in folder d, without following links."""
    total = files = 0
    for top, _, names in os.walk(d):
        for n in names:
            try:
                total += os.lstat(os.path.join(top, n)).st_size
            except OSError:
                pass                    # unreadable or just deleted
            files += 1
    return total, files


# --------------------------------------------------------------------------
# running commands
# --------------------------------------------------------------------------

def without_prompts(ssh):
    """The ssh command with BatchMode on, unless it already says something
    about it or isn't OpenSSH (which might not know the option)."""
    program = re.match(r"""\s*("[^"]*"|'[^']*'|\S+)""", ssh)
    name = re.split(r"[/\\]", program.group(1).strip("\"'"))[-1].lower()
    if name.removesuffix(".exe") != "ssh" or "batchmode" in ssh.lower():
        return ssh
    return ssh + " -o BatchMode=yes"


def split_command(command, windows=os.name == "nt"):
    """A command line as a list. On Windows, keep backslashes: they're part
    of paths there."""
    if not windows:
        return shlex.split(command)
    return [x[1:-1] if len(x) > 1 and x[0] == x[-1] and x[0] in "\"'" else x
            for x in shlex.split(command, posix=False)]


# git, git-annex and the server use UTF-8 on every system. Without this,
# Python would use the code page on Windows and garble names and passwords.
TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}


def _print(line):
    print(line, flush=True)


class Runner:
    """Runs git commands in a folder and streams their output to `out`."""

    def __init__(self, out=_print, batch=False):
        self.out = out
        self.env = dict(os.environ)
        self.env.setdefault("GIT_TERMINAL_PROMPT", "0" if batch else "1")
        self.batch = batch
        # git, git-annex and tdata's own ssh calls should all use the same
        # ssh. git-annex doesn't read git's core.sshCommand, so pass that on
        # in the environment. (Same order as git: GIT_SSH_COMMAND, then
        # core.sshCommand, then GIT_SSH.) Not the setting of the repository
        # we happen to be started in: it may be anybody's, and the dataset
        # we work on may be another one (see _env_for).
        self.ssh_given = bool(self.env.get("GIT_SSH_COMMAND"))
        ssh = self.env.get("GIT_SSH_COMMAND") or next(
            filter(None, (self._ssh_config(scope, "--includes")
                          for scope in ("--global", "--system"))), "")
        if not ssh and self.env.get("GIT_SSH"):
            ssh = shlex.quote(self.env["GIT_SSH"])
        self._use_ssh(self.env, ssh)
        self.local_ssh = {}             # folder: its own core.sshCommand
        self.flags = 0
        if batch and os.name == "nt":
            self.flags = subprocess.CREATE_NO_WINDOW

    def _ssh_config(self, *scope, cwd=None):
        """git's core.sshCommand, or ""."""
        try:
            p = subprocess.run(
                ["git", "config", *scope, "--get", "core.sshCommand"],
                cwd=cwd, env=self.env, stdin=subprocess.DEVNULL,
                capture_output=True, **TEXT,
                creationflags=subprocess.CREATE_NO_WINDOW
                if self.batch and os.name == "nt" else 0)
        except OSError:                 # no git, or no such folder
            return ""
        return p.stdout.strip() if p.returncode == 0 else ""

    def _use_ssh(self, env, ssh):
        if self.batch:
            # No terminal for a passphrase prompt: fail fast instead of
            # hanging. Use ssh-agent (or a key without passphrase).
            ssh = without_prompts(ssh or "ssh")
        if ssh:
            env["GIT_SSH_COMMAND"] = ssh
            # git-annex ignores GIT_SSH_COMMAND unless told to use it
            env.setdefault("GIT_ANNEX_USE_GIT_SSH", "1")

    def _env_for(self, cwd):
        """The environment for a command in this folder: a dataset may have
        a core.sshCommand of its own."""
        if self.ssh_given or cwd is None:
            return self.env
        key = str(cwd)
        if key not in self.local_ssh:
            self.local_ssh[key] = self._ssh_config("--local", cwd=cwd)
        if not self.local_ssh[key]:
            return self.env
        env = dict(self.env)
        self._use_ssh(env, self.local_ssh[key])
        return env

    def run(self, args, cwd=None, check=True, capture=False, quiet=False,
            input=None):
        env = self._env_for(cwd)
        if not quiet:
            self.out("$ " + " ".join(shlex.quote(a) for a in args))
        try:
            proc = subprocess.Popen(
                args, cwd=cwd, env=env,
                stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=self.flags, **TEXT)
        except FileNotFoundError:
            raise TdataError(f"'{args[0]}' is not installed or not on PATH")
        if input is not None:
            # In the background: a command that prints a lot while it reads
            # would otherwise wait for us while we wait for it.
            def feed():
                try:
                    with proc.stdin:
                        proc.stdin.write(input)
                except OSError:
                    pass  # it stopped before reading; its message says why
            threading.Thread(target=feed, daemon=True).start()
        lines = []
        with proc.stdout:
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                lines.append(line)
                if not capture and line.strip():
                    self.out("  " + line)
        rc = proc.wait()
        if check and rc != 0:
            if capture and not quiet:
                for line in lines[-20:]:
                    self.out("  " + line)
            error = f"command failed ({rc}): {' '.join(args[:3])} ..."
            if quiet:       # nothing was shown, so say here what went wrong
                error = "\n  ".join(
                    [error] + [x for x in lines if x.strip()][-8:])
            raise TdataError(error)
        return "\n".join(lines) if capture else rc

    def git(self, *args, cwd=None, **kw):
        return self.run(["git", *args], cwd=cwd, **kw)

    def annex(self, *args, cwd=None, **kw):
        return self.run(["git", "annex", *args], cwd=cwd, **kw)

    def config(self, key, cwd=None, scope=None):
        args = ["config"] + ([scope] if scope else []) + ["--get", key]
        try:
            return self.git(*args, cwd=cwd, capture=True, quiet=True,
                            check=True).strip()
        except TdataError:
            return ""


# --------------------------------------------------------------------------
# core operations (shared by CLI and GUI)
# --------------------------------------------------------------------------

class Tdata:
    def __init__(self, runner=None):
        self.r = runner or Runner()

    # ---- settings ----

    def server(self):
        s = self.r.config("tdata.server", scope="--global")
        if not s:
            raise TdataError("no server configured: run "
                             "'tdata config server ssh://git@HOST:PORT'")
        return s.rstrip("/")

    def set_server(self, url):
        url = url.strip().rstrip("/")
        if not (url.startswith("ssh://") or re.match(r"^[\w.-]+@[\w.-]+:?$", url)):
            raise TdataError("server should look like ssh://git@host:2222")
        self.r.git("config", "--global", "tdata.server", url)

    def prefix(self):
        return self.r.config("tdata.prefix", scope="--global") or DEFAULT_PREFIX

    def repo_path(self, name):
        name = name.strip().strip("/")
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._/+-]*$", name) or ".." in name:
            raise TdataError(f"invalid dataset name '{name}' (use letters, "
                             "digits, . _ - + /)")
        if name == "gitolite-admin":
            raise TdataError("that name is reserved")
        p = self.prefix()
        return name if not p or name.startswith(p) else p + name

    def url(self, name):
        s = self.server()
        if s.startswith("ssh://"):
            return f"{s}/{self.repo_path(name)}"
        return f"{s.rstrip(':')}:{self.repo_path(name)}"

    # ---- checks ----

    def check_tools(self):
        if not shutil.which("git"):
            raise TdataError("git is not installed (https://git-scm.com)")
        try:
            v = self.r.annex("version", "--raw", capture=True, quiet=True)
        except TdataError:
            raise TdataError("git-annex is not installed "
                             "(https://git-annex.branchable.com/install/)")
        return v.strip()

    def check_identity(self, cwd=None):
        if not (self.r.config("user.name", cwd=cwd)
                and self.r.config("user.email", cwd=cwd)):
            raise TdataError(
                "tell git who you are first:\n"
                '  git config --global user.name "Your Name"\n'
                '  git config --global user.email "you@example.org"')

    def dataset_dir(self, folder):
        folder = Path(folder or ".").resolve()
        if not folder.is_dir():
            raise TdataError(f"there is no folder {folder}")
        top = self.r.git("rev-parse", "--show-toplevel", cwd=folder,
                         capture=True, quiet=True, check=False)
        top = top.strip().splitlines()[-1] if top.strip() else ""
        if not top or not Path(top).is_dir():
            raise TdataError(f"{folder} is not a dataset checkout")
        if not self.r.config("annex.uuid", cwd=top):
            raise TdataError(f"{top} is a git repository but not a dataset "
                             "(no git-annex)")
        return Path(top)

    # ---- helpers ----

    def _has(self, d, ref):
        """Does this commit or branch exist here?"""
        return bool(self.r.git("rev-parse", "-q", "--verify", ref, cwd=d,
                               capture=True, quiet=True, check=False).strip())

    def _check_nested(self, d, repo=True):
        """Stop if d holds other git repositories: git would record only a
        pointer to them, and their files would never reach the server.
        Ignored ones, and pointers already in the dataset, are fine."""
        with tempfile.TemporaryDirectory() as tmp:
            git = ["git"]
            if not repo:        # let git look without changing the folder
                t = Path(tmp) / ".git"
                self.r.run(["git", f"--git-dir={t}", "init", "-q"], cwd=tmp,
                           capture=True, quiet=True)
                git += [f"--git-dir={t}", f"--work-tree={d}"]
            # git doesn't look into them: it lists each as "NAME/"
            out = self.r.run(git + ["ls-files", "-z", "--others",
                                    "--exclude-standard"], cwd=d,
                             capture=True, quiet=True)
        nested = [x.rstrip("/") for x in out.split("\0") if x.endswith("/")]
        if nested:
            shown = nested[:10]
            if len(nested) > 10:
                shown.append(f"... and {len(nested) - 10} more")
            raise TdataError(
                "these subfolders are git repositories (or datasets) of "
                "their own, so their files would not be sent:\n  "
                + "\n  ".join(shown) +
                "\nMove them out of the folder, or list them in .gitignore "
                "to leave them out. Nothing was changed")

    def _commit_all(self, d, message):
        self.r.annex("add", ".", cwd=d)          # large files -> annex
        self.r.git("add", "-A", ".", cwd=d)      # small files, deletions
        staged = self.r.git("diff", "--cached", "--quiet", cwd=d,
                            check=False, quiet=True)
        if staged == 0:
            self.r.out("nothing new to commit")
            return False
        self.r.git("commit", "-q", "-m", message, cwd=d)
        return True

    def _adjust_if_needed(self, d):
        # Windows and other filesystems without symlinks: git-annex keeps
        # files unlocked on an adjusted branch; sync handles the rest.
        if self.r.config("annex.crippledfilesystem", cwd=d) == "true":
            head = self.r.git("symbolic-ref", "--short", "HEAD", cwd=d,
                              capture=True, quiet=True, check=False)
            if not head.startswith("adjusted/"):
                self.r.annex("adjust", "--unlock", cwd=d)

    def _branch(self, d):
        """The dataset's branch, usually main."""
        branch = self.r.git("symbolic-ref", "--short", "HEAD", cwd=d,
                            capture=True, quiet=True, check=False).strip()
        # adjusted/main(unlocked), on Windows, stands for main
        m = ADJUSTED.fullmatch(branch)
        return m.group(1) if m else branch

    def _adjusted_refs(self, d):
        """On an adjusted branch (Windows): {ref: commit} of what git-annex
        keeps about it, and the tree of the files. Else None."""
        def sha(ref):
            return self.r.git("rev-parse", "--verify", "-q", ref, cwd=d,
                              capture=True, quiet=True, check=False).strip()

        branch = self.r.git("symbolic-ref", "--short", "HEAD", cwd=d,
                            capture=True, quiet=True, check=False).strip()
        m = ADJUSTED.fullmatch(branch)
        if not m:
            return None
        refs = {ref: sha(ref) for ref in (f"refs/heads/{m.group(1)}",
                                          f"refs/basis/{branch}",
                                          f"refs/heads/{branch}")}
        return refs, sha("HEAD^{tree}")

    def _merge(self, d):
        """Bring the server's changes in; send nothing.

        'git annex sync' alone isn't enough: if the same small file changed
        on both sides, it still sends this side's version, as synced/main,
        and then nobody else can sync until somebody merges by hand. So
        look first, and stop before anything is merged or sent. (It keeps
        both versions of files in git-annex, so those don't matter.)"""
        self.r.git("fetch", "-q", "--prune", "origin", cwd=d)
        branch = self._branch(d)
        main, synced = f"origin/{branch}", f"origin/synced/{branch}"
        before = self.r.git("rev-parse", "--verify", "-q", "HEAD", cwd=d,
                            capture=True, quiet=True, check=False).strip()
        how = ("sync", "--no-commit", "--no-push", "--no-content", "origin")
        if self._has(d, f"refs/remotes/{main}"):
            small, big = self._clashes(d, "HEAD", main)
            # Changes that somebody sent with plain git-annex and that
            # still have to be merged by hand: leave them out.
            if (self._has(d, f"refs/remotes/{synced}")
                    and self.r.git("merge-base", "--is-ancestor", synced,
                                   main, cwd=d, quiet=True, check=False) != 0
                    and (self._clashes(d, main, synced)[0]
                         or self._clashes(d, "HEAD", synced)[0])):
                self.r.out(
                    "note: changes somebody sent with git-annex are waiting "
                    f"on the server (branch synced/{branch}). They clash with "
                    "the dataset and aren't included until they are merged")
                how = ("merge", main)
                small.update(big)       # this doesn't keep both versions
            if small:
                raise TdataError(self._clash_message(d, main, small))
        self._merge_with(d, *how)
        added = self.r.git("diff", "--name-only", "--diff-filter=A", "-z",
                           before, "HEAD", "--", cwd=d, capture=True,
                           quiet=True, check=False).split("\0")
        kept = [x for x in added if re.search(r"\.variant-[0-9a-f]+", x)]
        if kept:
            self.r.out("note: a big file changed on both sides; every version "
                       "was kept, under these names:")
            for name in kept:
                self.r.out("  " + printable(name))

    def _clashes(self, d, ours, theirs):
        """Files changed differently in two commits since they parted, from
        a trial merge that touches nothing: ({small}, {big}), each {name:
        still exists in theirs}. big: files in git-annex. Finds nothing with
        a git older than 2.38, which can't do this."""
        out = self.r.git("merge-tree", "--write-tree", "--no-messages", "-z",
                         ours, theirs, cwd=d, capture=True, quiet=True,
                         check=False)
        files = {}
        for x in out.split("\0"):
            m = re.fullmatch(r"(\d{6}) ([0-9a-f]{40,64}) ([123])\t(.+)", x,
                             re.DOTALL)
            if m:
                files.setdefault(m[4], {})[m[3]] = (m[1], m[2])
        # A file and a link of the same name are listed as f and f~HEAD.
        for name in list(files):
            top = name.rpartition("~")[0]
            if top in files:
                files[top].update(files.pop(name))
        small, big = {}, {}
        for name, sides in files.items():
            keys = {n: self._annex_key(d, *x) for n, x in sides.items()}
            if not keys.get("2") and not keys.get("3"):
                small[name] = "3" in sides
                continue
            # On an adjusted branch every big file is stored differently
            # from main, so compare what's in them.
            base, us, them = (keys.get(n) or sides.get(n) for n in "123")
            if us != them and base not in (us, them):
                big[name] = "3" in sides
        return small, big

    def _annex_key(self, d, mode, sha):
        """The git-annex key a link or unlocked file in git stands for."""
        text = self.r.git("cat-file", "blob", sha, cwd=d, capture=True,
                          quiet=True, check=False)
        line = text.partition("\n")[0]
        if line.startswith("/annex/objects/") or (
                mode == "120000" and "annex/objects/" in line):
            return line.rpartition("/")[2]
        return None

    @staticmethod
    def _clash_message(d, main, files):
        files = sorted(files.items())
        easy = [x for x in files if SAFE_NAME.fullmatch(x[0])]
        if not SAFE_NAME.fullmatch(main):
            main, easy = "origin/BRANCH", []
        hard = [x for x in files if x not in easy]

        def command(name, there):
            return (f"  git checkout {main} -- {name}" if there else
                    f"  git rm -q -- {name}")

        lines = ["these files changed both here and on the server:"]
        lines += [f"  {printable(name)}"
                  + ("" if there else "   (deleted on the server)")
                  for name, there in files]
        lines.append(
            "Your version is still here; nothing was sent. To combine the "
            "two, copy your version of these files to somewhere outside "
            f"the dataset, then run in {d}:")
        # Only the command on each line: people paste them.
        lines += [command(f'"{name}"', there) for name, there in easy]
        if hard:
            lines.append("(for each file with unusual characters in its name, "
                         "with that name, quoted for your shell, as FILE:)")
            lines += dict.fromkeys(command("FILE", x[1]) for x in hard)
        return "\n".join(lines + [
            "  tdata update",
            "Now you have the server's version. Make your changes to it "
            "and run 'tdata update' again"])

    def _merge_with(self, d, *command):
        """Run a git-annex command that merges.

        On an adjusted branch it merges into main first and into the files
        second. If the second step fails, e.g. because it would overwrite
        local edits, it still records the merge as done, and later syncs
        never bring those changes in. So if a sync fails and the files are
        as they were, put its records back: the next one merges again."""
        before = self._adjusted_refs(d)
        try:
            self.r.annex(*command, cwd=d)
        except TdataError:
            after = before and self._adjusted_refs(d)
            if after and after[1] == before[1] and all(before[0].values()):
                # -z and one transaction: all of them or none
                changes = "".join(
                    f"update {ref}\0{old}\0{after[0][ref]}\0"
                    for ref, old in before[0].items()
                    if after[0].get(ref) != old)
                if changes:
                    self.r.git("update-ref", "-z", "--stdin", cwd=d,
                               input=changes, quiet=True)
            raise

    def _send(self, d):
        self._merge(d)
        # Content first, then git: the server refreshes its web copy when
        # the git push arrives, and by then the content is there.
        self.r.git("config", "--unset", "remote.origin.annex-ignore",
                   cwd=d, check=False, quiet=True)
        self.r.annex("copy", "--to", "origin", ".", cwd=d)
        sync = ("sync", "--no-pull", "--no-content", "origin")
        rc = self.r.annex(*sync, cwd=d, check=False)
        if rc == 0:
            return
        # git-annex from early 2024 and before also fails if only its extra
        # copy, synced/main, was refused: that happens while somebody else's
        # clashing changes wait there. Look at what the server has now.
        if not self._arrived(d):
            raise TdataError(f"command failed ({rc}): git annex sync ...")
        self.r.out("note: everything was sent. git-annex only failed to "
                   "update its extra copy of the branch on the server")

    def _arrived(self, d):
        """Does the server have all commits and git-annex's records?"""
        def has(theirs, ours):
            return self.r.git("merge-base", "--is-ancestor", ours, theirs,
                              cwd=d, quiet=True, check=False) == 0

        if self.r.git("fetch", "-q", "--prune", "origin", cwd=d,
                      check=False) != 0:
            return False
        branch = self._branch(d)
        return (has(f"refs/remotes/origin/{branch}", f"refs/heads/{branch}")
                and any(has(f"refs/remotes/origin/{x}",
                            "refs/heads/git-annex")
                        for x in ("git-annex", "synced/git-annex")))

    # ---- commands ----

    def _ssh(self, *command):
        """ssh argv for running a gitolite command on the server."""
        u = urlsplit(self.server() if "://" in self.server()
                     else "ssh://" + self.server().rstrip(":"))
        # Same ssh command git and git-annex use (see Runner).
        args = split_command(self.r.env.get("GIT_SSH_COMMAND") or "ssh")
        if u.port:
            args += ["-p", str(u.port)]
        return args + [f"{u.username or 'git'}@{u.hostname}", *command]

    def rights(self):
        """What the server lets you do, from gitolite's 'info' command.

        Returns (user, can_create, {dataset: "R" or "RW"}).
        """
        text = self.r.run(self._ssh("info"), capture=True, quiet=True)
        m = re.search(r"^hello (\S+),", text, re.M)
        if not m:
            raise TdataError("could not read your user name from the server")
        can_create, repos = False, {}
        for line in text.splitlines():
            if "\t" not in line:
                continue
            perm, name = line.split("\t", 1)
            letters = perm.split()
            if "C" in letters:          # a pattern you may create under
                can_create = True
            elif ("R" in letters and name != "gitolite-admin"
                  and re.fullmatch(r"[0-9a-zA-Z][-0-9a-zA-Z._@/+]*", name)):
                # (skips wildcard patterns, which aren't real datasets)
                repos[name] = "RW" if "W" in letters else "R"
        return m.group(1), can_create, repos

    def whoami(self):
        """Your user name on the server (also your web login)."""
        return self.rights()[0]

    @staticmethod
    def _repo_name(url):
        """Dataset path on the server from a remote URL."""
        if "://" in url:
            path = urlsplit(url).path
        else:                           # scp style: git@host:name
            path = url.split(":", 1)[-1]
        path = path.strip("/")
        return path[:-4] if path.endswith(".git") else path

    def rights_for(self, folder=None):
        """(user, can_create, access) with one call to the server.

        access is "RW" or "R" for the dataset in folder, "" if you have no
        access to it, and None if folder isn't a dataset checkout.
        """
        user, can_create, repos = self.rights()
        try:
            d = self.dataset_dir(folder)
        except TdataError:
            return user, can_create, None
        name = self._repo_name(self.r.config("remote.origin.url", cwd=d) or "")
        return user, can_create, repos.get(name, "")

    def _access(self, d):
        """'R' or 'RW' for the dataset in folder d (None if not listed)."""
        name = self._repo_name(self.r.config("remote.origin.url", cwd=d) or "")
        user, _, repos = self.rights()
        return user, name, repos.get(name)

    def web_password(self, password):
        """Set your password for the web (HTTPS/WebDAV) side."""
        if not password or "\n" in password or len(password) < 10:
            raise TdataError("use a password of at least 10 characters")
        user = self.whoami()
        # gitolite's htpasswd command reads the new password from stdin.
        self.r.run(self._ssh("htpasswd"), capture=True, input=password + "\n")
        self.r.out(f"done: web login is '{user}' with your new password")
        return user

    def list(self):
        user, can_create, repos = self.rights()
        self.r.out(f"you are '{user}'"
                   + ("; you can create datasets" if can_create else ""))
        names = sorted(repos.items())
        for name, perm in names:
            p = self.prefix()
            shown = name[len(p):] if p and name.startswith(p) else name
            self.r.out(f"  {'read/write' if 'W' in perm else 'read only':<10}  {shown}")
        if not names:
            self.r.out("  (no datasets you can read)")
        for name, url in self._web_only().items():
            self.r.out(f"  {'web only':<10}  {name}   ({url})")
        return names

    def _web_only(self):
        """{name: address} of plain folders served over HTTPS only (not
        datasets). Older servers don't have the command: then it's empty."""
        web = self.r.run(self._ssh("web-only"), capture=True, quiet=True,
                         check=False)
        return dict(x.split("\t", 1) for x in web.splitlines() if "\t" in x)

    def create(self, name, folder=None, message=None, confirm=None):
        """Publish a folder as a new dataset, or continue if an earlier
        'create' in it was interrupted. If confirm is given, it's called
        with a description of the folder first; nothing is changed unless
        it returns true. Returns the folder, or None if refused."""
        self.check_tools()
        url = self.url(name)
        d = Path(folder or Path(name).name).resolve()
        resuming = (d / ".git").exists()
        if resuming and not self._creating(d):
            raise TdataError(f"{d} is already a git repository")
        ga = d / ".gitattributes"
        if ga.is_symlink() or (ga.exists() and not ga.is_file()):
            raise TdataError(f"{ga} must be an ordinary file (git ignores "
                             "links here); replace or remove it first")
        self.check_identity()
        user, can_create, repos = self.rights()
        if not can_create:
            raise TdataError(
                f"'{user}' may not create datasets; ask an admin to run "
                f"'ssh git@SERVER roles add {user} creators'")
        published = self._check_new_name(name, d, repos, resuming)
        if d.is_dir():
            self._check_nested(d, repo=resuming)
        if confirm is not None:
            size, files = folder_size(d)
            what = ("This continues an interrupted 'create' of" if resuming
                    else "This makes a new")
            if not confirm(f"{what} dataset '{name}' from "
                           f"everything in\n{d}\n({files} file"
                           f"{'' if files == 1 else 's'}, {human_size(size)}) "
                           f"and uploads it."):
                self.r.out("cancelled; nothing was changed")
                return None
        try:
            self._create(name, url, d, message, user, published, resuming)
        except TdataError as e:
            raise TdataError(f"{e}\nThe dataset isn't complete yet. Once the "
                             "problem is solved, run the same 'tdata create' "
                             "again: it continues where it stopped") from e
        except KeyboardInterrupt:
            self.r.out("interrupted; run the same 'tdata create' again to "
                       "continue")
            raise
        self.r.out(f"done: dataset {name} is on the server")
        return d

    def _create(self, name, url, d, message, user, published, resuming):
        """The steps of create. Each can be repeated after an interruption."""
        d.mkdir(parents=True, exist_ok=True)
        self.r.out(f"{'continuing' if resuming else 'creating'} dataset "
                   f"{name} from {d}")
        if not resuming:
            self.r.git("init", "-q", cwd=d)
            self.r.git("config", CREATING_KEY, "true", cwd=d)
        # With a commit, the set-up below was finished. Don't repeat it:
        # on Windows 'annex init' would then switch branches.
        if not (resuming and self._has(d, "HEAD")):
            self.r.git("symbolic-ref", "HEAD", f"refs/heads/{BRANCH}", cwd=d)
            # The description is stored on the server; without one git-annex
            # uses user@hostname:path, which leaks local account details.
            self.r.annex(*ANNEX_INIT, f"{user}'s original copy", cwd=d)
            # The creator keeps a full copy: 'pull' downloads everything new.
            self.r.annex("wanted", ".", "anything", cwd=d)
            self._write_attributes(d)
        if (not self._commit_all(d, message or f"Create dataset {name}")
                and not self._has(d, "HEAD")):
            raise TdataError("nothing to commit")
        if self.r.config("remote.origin.url", cwd=d):
            self.r.git("remote", "set-url", "origin", url, cwd=d)
        else:
            self.r.git("remote", "add", "origin", url, cwd=d)
        if not published:
            # A plain git push creates the repository on the server;
            # git-annex can only talk to it once it exists.
            self.r.git("push", "-q", "-u", "origin", BRANCH, "git-annex",
                       cwd=d)
        self._send(d)
        self._created(d)

    def _creating(self, d):
        """Was a 'create' in this folder interrupted?"""
        return self.r.config(CREATING_KEY, cwd=d, scope="--local") == "true"

    def _created(self, d):
        self._adjust_if_needed(d)
        self.r.git("config", "--unset", CREATING_KEY, cwd=d, check=False,
                   quiet=True)

    def _check_new_name(self, name, d, repos, resuming):
        """Stop if the name is taken. True if it's this folder's own
        dataset, from an interrupted create that got as far as the push."""
        path = self.repo_path(name).removesuffix(".git")
        state = None
        if resuming:
            old = self._repo_name(self.r.config("remote.origin.url", cwd=d))
            if old in repos and self._has(d, "HEAD"):
                state = self._history_on_server(d)
            if state == "ours" and old != path:
                raise TdataError(
                    f"{d} is already partly on the server as '{old}'; finish "
                    f"that with 'tdata create {old}'")
            if old != path:
                state = None
        if path in repos and state not in ("ours", "empty"):
            raise TdataError(
                f"there already is a dataset '{path}' on the server; choose "
                "another name. To change that dataset, check it out and use "
                "'tdata update'")
        web = self._web_only()
        if path in web:
            raise TdataError(f"'{path}' is a folder served over HTTPS only "
                             f"({web[path]}); choose another name")
        return state == "ours"

    def _history_on_server(self, d):
        """What origin has: "empty" (the push that made it was cut off),
        "ours" (shares history with this folder) or "other"."""
        self.r.git("fetch", "-q", "--prune", "origin", cwd=d, capture=True,
                   quiet=True)
        refs = self.r.git("for-each-ref", "--format=%(refname)",
                          "refs/remotes/origin", cwd=d, capture=True,
                          quiet=True)
        if not refs.strip():
            return "empty"
        base = self.r.git("merge-base", f"refs/heads/{BRANCH}",
                          f"refs/remotes/origin/{BRANCH}", cwd=d,
                          capture=True, quiet=True, check=False).strip()
        return "ours" if re.fullmatch(r"[0-9a-f]{40,64}", base) else "other"

    def _write_attributes(self, d):
        ga = d / ".gitattributes"
        try:
            old = ga.read_bytes() if ga.exists() else b""
            new = with_our_attributes(old)
            if new != old:
                ga.write_bytes(new)
        except OSError as e:
            raise TdataError(f"can't write {ga}: {e.strerror}")
        if old and new != old:
            self.r.out("added tdata's rules to the folder's .gitattributes: "
                       "files are stored byte for byte, big ones in git-annex")
        # A .gitattributes further down overrides the one at the top.
        for top, dirs, names in os.walk(d):
            if ".git" in dirs:
                dirs.remove(".git")
            if Path(top) != d and ".gitattributes" in names:
                self.r.out(f"note: {Path(top) / '.gitattributes'} has its own "
                           "rules for that folder; if they set 'text' or "
                           "'eol', line endings there may change")

    def download_size(self, d):
        """(bytes, files, files of unknown size) not yet present in d.

        git-annex keys carry the file size, so this needs no download.
        """
        out = self.r.annex("find", "--not", "--in=here",
                           "--format=${bytesize}\\n", ".", cwd=d,
                           capture=True, quiet=True, check=False)
        total = files = unknown = 0
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            files += 1
            if line.isdigit():
                total += int(line)
            else:
                unknown += 1
        return total, files, unknown

    def checkout(self, name, folder=None, data=True, confirm=None,
                 full_copy=None):
        """Clone a dataset. With data, download everything; if confirm is
        given, it's called with a description of the download first and
        returns "yes", "no" (file names only) or "always" (yes, and don't
        ask again). full_copy="LABEL" makes a counted full copy instead."""
        self.check_tools()
        url = self.url(name)
        d = Path(folder or Path(name).name).resolve()
        if d.exists() and any(d.iterdir()):
            raise TdataError(f"{d} exists and is not empty")
        if full_copy is not None:
            label = self._full_copy_label(name, full_copy)
        self.r.git("clone", url, str(d))
        self._ensure_branch(d)
        if full_copy is not None:
            return self._make_full_copy(name, d, label)
        # A checkout is a throwaway working copy: keep it out of the
        # server's records (annex.private) and never count it as a backup
        # (untrusted), so nobody relies on a laptop copy of the data.
        self.r.git("config", "annex.private", "true", cwd=d)
        self.r.annex(*ANNEX_INIT, cwd=d)
        self.r.annex("untrust", "here", cwd=d, capture=True, quiet=True)
        if data:
            data = self._confirm_download(d, confirm)
        # What 'pull' downloads from now on: everything, or only files
        # whose content is already here.
        self.r.annex("wanted", ".", "anything" if data else "present", cwd=d)
        if data:
            self.r.annex("get", "--from", "origin", ".", cwd=d)
            self.r.out(f"done: {name} is in {d}")
        else:
            self.r.out(f"done: {name} is in {d} (file names only; download "
                       f"with 'tdata get FILE...' or 'tdata get .')")
        return d

    def _full_copy_label(self, name, label):
        """Check a full copy is possible before anything is downloaded."""
        label = label.strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", label):
            raise TdataError(f"full copy name '{label}' should be a short "
                             "name like daq1 (letters, digits, . _ -)")
        user, _, repos = self.rights()
        if repos.get(self.repo_path(name)) != "RW":
            raise TdataError(
                f"a full copy reports back to the server, so '{user}' needs "
                f"write access to {name}: ask an admin to make you an "
                f"uploader, or the dataset's owner to run "
                f"'ssh git@SERVER perms {name} + WRITERS {user}'")
        return label

    def _make_full_copy(self, name, d, label):
        """A copy that keeps everything and counts as a backup (e.g. on a
        DAQ machine): recorded on the server, semitrusted, in git-annex's
        standard 'backup' group."""
        self.r.annex(*ANNEX_INIT, f"{label} (full copy)", cwd=d)
        # Set before the server first hears of this copy: the server
        # untrusts new copies that have no trust setting at all.
        self.r.annex("semitrust", "here", cwd=d, capture=True, quiet=True)
        self.r.annex("group", "here", "backup", cwd=d, capture=True,
                     quiet=True)
        self.r.annex("wanted", "here", "standard", cwd=d)
        self.r.git("config", FULL_COPY_KEY, "true", cwd=d)
        total, files, _ = self.download_size(d)
        if files:
            self.r.out(f"this full copy downloads {human_size(total)} in "
                       f"{files} file{'' if files == 1 else 's'}")
        self.r.annex("get", "--from", "origin", ".", cwd=d)
        self._report(d)
        self.r.out(f"done: full copy '{label}' of {name} is in {d}; it "
                   f"counts as a backup. Keep it current with 'tdata pull'.")
        return d

    def _report(self, d):
        """Tell the server what this copy holds (git-annex branch only)."""
        self.r.annex("sync", "--only-annex", "--no-content", "origin", cwd=d)

    def _confirm_download(self, d, confirm):
        """Say how much a full checkout downloads; ask if confirm is set.
        True = download everything."""
        total, files, unknown = self.download_size(d)
        if not files:
            return True
        what = (f"{human_size(total)} in {files} file"
                f"{'' if files == 1 else 's'}")
        if unknown:
            what += f" (plus {unknown} of unknown size)"
        self.r.out(f"this checkout downloads {what}")
        if confirm is None or self.r.config(ASK_KEY, scope="--global") == "false":
            return True
        answer = confirm(f"This will download {what} into {d}.")
        if answer == "always":
            self.r.git("config", "--global", ASK_KEY, "false")
            self.r.out(f"not asking again (undo: git config --global "
                       f"--unset {ASK_KEY})")
        return answer in ("yes", "always")

    def _ensure_branch(self, d):
        """Check out a branch if the clone left none.

        git clone follows the server's HEAD; when HEAD names a branch the
        repository doesn't have (e.g. HEAD is main but the data was pushed
        as master), it leaves an empty folder. Use main or master instead.
        """
        if self._has(d, "HEAD"):
            return
        for b in dict.fromkeys((BRANCH, "main", "master")):
            if self._has(d, f"refs/remotes/origin/{b}"):
                self.r.git("checkout", "-q", "-B", b, "--track",
                           f"origin/{b}", cwd=d)
                return
        raise TdataError("the dataset on the server has no main or master "
                         "branch; ask its owner or an admin")

    def pull(self, folder=None):
        d = self.dataset_dir(folder)
        # 'get --auto' fetches what this copy wants; with nothing set it
        # fetches nothing (the server's copy satisfies git-annex). Copies
        # made by older versions of tdata may lack the setting.
        wanted = self.r.annex("wanted", ".", cwd=d, capture=True, quiet=True,
                              check=False).strip()
        if not wanted:
            self.r.annex("wanted", ".", "anything", cwd=d)
        # This doesn't commit: getting updates must not record your own
        # changes; that's what 'update' does.
        try:
            self._merge(d)
        except TdataError as e:
            if not self._changes(d):
                raise
            raise TdataError(
                f"{e}\nYou have local changes; they are untouched. If the "
                "messages say they would be overwritten, the same files also "
                "changed on the server: copy yours to somewhere outside the "
                "dataset, undo them here with 'git checkout -- FILE', and "
                "pull again") from e
        full_copy = self.r.config(FULL_COPY_KEY, cwd=d) == "true"
        # A full copy is there to hold everything.
        missing, dropped = (None, None) if full_copy else self._dropped(d)
        if not dropped:
            self.r.annex("get", "--auto", "--from", "origin", ".", cwd=d)
        else:
            wanted = [x for x in missing if x not in dropped]
            if wanted:
                self.r.annex("get", "--auto", "--from", "origin", "--batch",
                             "-z", cwd=d, input="".join(x + "\0" for x in wanted))
            n = len(dropped)
            self.r.out(f"not downloaded: {n} file{'' if n == 1 else 's'} you "
                       "dropped here ('tdata get FILE' brings them back)")
        if full_copy:
            self._report(d)
        self.r.out("done: up to date with the server")

    # ---- dropped files ----

    def _find(self, d, match, paths=(".",), cwd=None, check=True):
        """Annexed files under paths that match, as paths from the top of
        the dataset. Paths count from cwd (default: the top)."""
        cwd = cwd or d
        out = self.r.annex("find", *match, "--print0", *paths, cwd=cwd,
                           capture=True, quiet=True, check=check)
        found = []
        # Each name ends in a NUL; a message git-annex printed before one
        # ends in a newline.
        for x in out.split("\0")[:-1]:
            x = os.path.join(cwd, x.rsplit("\n", 1)[-1])
            found.append(Path(os.path.relpath(x, d)).as_posix())
        return found

    def _dropped_file(self, d):
        return Path(self.r.git("rev-parse", "--absolute-git-dir", cwd=d,
                               capture=True, quiet=True).strip()) / DROPPED_FILE

    def _read_dropped(self, d):
        try:
            return set(json.loads(
                self._dropped_file(d).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return set()

    def _write_dropped(self, d, names):
        f = self._dropped_file(d)
        tmp = f.with_name(f.name + ".new")
        tmp.write_text(json.dumps(sorted(names), indent=0), encoding="utf-8")
        tmp.replace(f)

    def _dropped(self, d):
        """(files not here, those of them that were dropped on purpose).
        Forgets files that are back, e.g. after a plain 'git annex get'."""
        noted = self._read_dropped(d)
        if not noted:
            return [], set()
        missing = self._find(d, ["--not", "--in=here"])
        dropped = noted.intersection(missing)
        if dropped != noted:
            self._write_dropped(d, dropped)
        return missing, dropped

    def _changes(self, d):
        """Local changes that aren't committed, as 'git status' lines."""
        out = self.r.git("status", "--short", cwd=d, capture=True, quiet=True)
        return [x for x in out.splitlines() if x.strip()]

    def _unsent(self, d):
        """Number of commits made here that the server doesn't have (as of
        the last contact with it)."""
        branch = self._branch(d)
        # Merges and git-annex's own commits aren't anybody's changes. The
        # prefix tells commits from an error message (no such branch).
        out = self.r.git("log", "--no-merges", "--format=commit:%s",
                         f"refs/remotes/origin/{branch}..HEAD", "--", cwd=d,
                         capture=True, quiet=True, check=False)
        return len([x for x in out.splitlines() if x.startswith("commit:")
                    and x != "commit:" + ADJUSTED_COMMIT])

    def update(self, folder=None, message=None):
        d = self.dataset_dir(folder)
        self.check_identity(cwd=d)
        user, name, access = self._access(d)
        creating = self._creating(d)
        if creating and access is None:
            raise TdataError(f"{d} isn't on the server yet: run 'tdata "
                             "create' on it again to finish publishing it")
        if access != "RW":
            raise TdataError(
                f"'{user}' can only read {name}; to send updates, ask an "
                f"admin to make you an uploader, or the dataset's owner to "
                f"run 'ssh git@SERVER perms {name} + WRITERS {user}'")
        self._check_nested(d)
        self._commit_all(d, message or "Update data")
        self._send(d)
        if creating:            # this sent everything 'create' still had to
            self._created(d)
        self.r.out("done: your changes are on the server")

    # get and drop run in the folder you're in (or gave with -C), not the
    # top of the dataset, so paths mean what they mean in any other command.

    def get(self, paths, folder=None):
        d = self.dataset_dir(folder)
        cwd = Path(folder or ".").resolve()
        # First, so that 'pull' finishes the job if this is interrupted.
        dropped = self._read_dropped(d)
        if dropped:
            back = self._find(d, ["--include=*"], paths, cwd, check=False)
            if dropped.intersection(back):
                self._write_dropped(d, dropped.difference(back))
        self.r.annex("get", "--from", "origin", *paths, cwd=cwd)

    def drop(self, paths, folder=None):
        d = self.dataset_dir(folder)
        cwd = Path(folder or ".").resolve()
        try:
            # git-annex refuses unless the server holds a copy.
            self.r.annex("drop", *paths, cwd=cwd)
        finally:
            # Also if only some could be dropped.
            gone = self._find(d, ["--not", "--in=here"], paths, cwd,
                              check=False)
            if gone:
                self._write_dropped(d, self._read_dropped(d).union(gone))
        if self.r.config(FULL_COPY_KEY, cwd=d) == "true":
            self.r.out("this is a full copy: the next 'tdata pull' downloads "
                       "everything again")

    def status(self, folder=None):
        d = self.dataset_dir(folder)
        origin = self.r.config("remote.origin.url", cwd=d)
        self.r.out(f"dataset folder: {d}")
        self.r.out(f"server:         {origin}")
        try:
            user, _, access = self._access(d)
            self.r.out(f"your access:    "
                       + {"RW": "read/write", "R": "read only"}.get(
                           access, "none (or the server is unreachable)")
                       + f" (as '{user}')")
        except TdataError as e:
            self.r.out(f"your access:    unknown ({e})")
        if self.r.config(FULL_COPY_KEY, cwd=d) == "true":
            self.r.out("this copy:      full copy, counted as a backup")
        elif self.r.config("annex.private", cwd=d) == "true":
            self.r.out("this copy:      checkout, not counted as a backup")
        if self._creating(d):
            self.r.out("not completely on the server: 'tdata create' was "
                       "interrupted; run it again to continue")
        changes = self._changes(d)
        unsent = self._unsent(d)
        missing = self.r.annex("find", "--not", "--in=here", cwd=d,
                               capture=True, quiet=True, check=False)
        n_missing = len([x for x in missing.splitlines() if x.strip()])
        if changes:
            self.r.out("changed files (send them with 'update'):")
            for line in changes:
                self.r.out("  " + line)
        if unsent:
            self.r.out(f"committed here but not on the server: {unsent} "
                       f"change{'' if unsent == 1 else 's'} (send with "
                       "'update')")
        if not changes and not unsent:
            self.r.out("no local changes")
        n_dropped = len(self._dropped(d)[1]) if n_missing else 0
        self.r.out(f"files not downloaded here: {n_missing}"
                   + (" (use 'get' or 'pull')" if n_missing else ""))
        if n_dropped:
            self.r.out(f"  {n_dropped} of them dropped here: only 'get' "
                       "brings those back")
