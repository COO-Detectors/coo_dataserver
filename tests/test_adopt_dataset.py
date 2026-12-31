"""Tests of server/adopt-dataset on its own, with small stand-ins for git-annex,
gitolite and rsync: what it refuses, and that a refusal changes nothing.

Needs only bash, perl, git and util-linux. The real tools run in
test_server.py.
"""

import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "server" / "adopt-dataset"

# 'fsck' treats content that says "damaged" as git-annex does: moves it to
# annex/bad. 'find' in a bare repository lists what the file 'missing' says.
FAKE_ANNEX = r"""#!/bin/sh
echo "$*" >> "$HOME/annex-calls"
case $1 in
    init) git config annex.uuid web ;;
    fsck) [ ! -e "$HOME/crash" ] || { echo "out of memory" >&2; exit 137; }
          ok=true; [ ! -e "$HOME/unreadable" ] || ok=false
          [ ! -d annex/objects ] || find annex/objects -type f | while read -r k; do
              k=$(basename "$k" | sed 's/%/\//g; s/&c/:/g; s/&a/\&/g')
              printf '{"command":"fsck","key":"%s","success":%s}\n' "$k" $ok
          done
          $ok || { echo "input/output error" >&2; exit 1; }
          f=$(grep -rl damaged annex/objects) || {
              [ ! -e "$HOME/missing" ] || { echo "no known copies"; exit 1; }
              exit 0; }
          mkdir -p annex/bad; chmod -R u+w annex/objects
          mv "$f" annex/bad/; echo "Bad file content"; exit 1 ;;
    find) case $* in *--branch*) cat "$HOME/missing" 2>/dev/null ;; esac; exit 0 ;;
esac
"""

FAKE_GITOLITE = """#!/bin/sh
[ ! -e "$HOME/broken-setup" ] || exit 1
find "$HOME/repositories" -name '*.git' -prune | while read -r r; do
    for h in update post-receive; do
        printf '#!/bin/sh\\n' > "$r/hooks/$h"; chmod 755 "$r/hooks/$h"
    done
done
"""

# rsync -rlnc --delete --itemize-changes A/ B/
FAKE_RSYNC = """#!/bin/sh
[ ! -e "$HOME/changed" ] || echo x >> "$4/description"
diff -rq "$4" "$5" || [ $? -eq 1 ]
"""


def setUpModule():
    for tool in ("bash", "perl", "git", "flock", "setsid", "diff"):
        if not shutil.which(tool):
            raise unittest.SkipTest(f"{tool} is not installed")
    if os.geteuid() == 0:
        raise unittest.SkipTest("as root, the script needs the server's git user")


def snapshot(top):
    """Every path below top with its type, mode, time and content."""
    found = {}
    for p in sorted(top.rglob("*")):
        st = p.lstat()
        what = (os.readlink(p) if p.is_symlink() else
                hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "")
        found[str(p.relative_to(top))] = (st.st_mode, st.st_mtime_ns, what)
    return found


class AdoptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="adopt-dataset-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "git"
        self.repos = self.home / "repositories"
        self.www = self.tmp / "www"
        for d in (self.repos, self.www, self.home / "bin"):
            d.mkdir(parents=True)
        for name, text in (("git-annex", FAKE_ANNEX), ("rsync", FAKE_RSYNC),
                           ("gitolite", FAKE_GITOLITE)):
            f = self.home / "bin" / name
            f.write_text(text)
            f.chmod(0o755)
        (self.tmp / "env").write_text(
            f"WWW_ROOT={self.www}\nREPO_BASE={self.repos}\n"
            f"STATE_DIR={self.home / 'state'}\n")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("GIT_")}
        self.env.update(HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                        COO_DATASERVER_ENV=str(self.tmp / "env"),
                        PATH=f"{self.home / 'bin'}:{os.environ['PATH']}")
        for key, value in (("user.name", "t"), ("user.email", "t@test"),
                           ("init.defaultBranch", "main")):
            self.git("config", "--global", key, value)
        self.repo(self.repos / "gitolite-admin.git", {
            "keydir/alice@laptop.pub": "k", "keydir/bob.pub": "k"})
        self.cmd("gitolite", "setup")
        # as an old gitolite-less server might have it
        self.src = self.annex(self.tmp / "old" / "run1.git")

    def cmd(self, *args, check=True):
        p = subprocess.run([str(a) for a in args], env=self.env, text=True,
                           cwd=self.tmp, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if check:
            self.assertEqual(p.returncode, 0, p.stdout)
        return p

    def git(self, *args):
        return self.cmd("git", *args).stdout.strip()

    def repo(self, bare, files, branch="main"):
        """A new bare repository with one commit."""
        self.git("init", "-q", "--bare", bare)
        work = Path(tempfile.mkdtemp(dir=self.tmp))
        self.git("clone", "-q", bare, work)
        for name, text in files.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(text)
        self.git("-C", work, "add", "-A")
        self.git("-C", work, "commit", "-qm", "x")
        self.git("-C", work, "push", "-q", "origin", f"HEAD:{branch}")
        shutil.rmtree(work)
        return bare

    def annex(self, bare, uuid="uuid-1", branch="main"):
        """A bare repository that looks like a git-annex one."""
        self.repo(bare, {"a.txt": "1\n"}, branch)
        self.git("--git-dir", bare, "branch", "git-annex", branch)
        self.git("--git-dir", bare, "config", "annex.uuid", uuid)
        d = bare / "annex/objects/f87/4d5/KEY"
        d.mkdir(parents=True)
        (d / "KEY").write_text("content")
        (d / "KEY").chmod(0o444)
        d.chmod(0o555)
        self.addCleanup(d.chmod, 0o755)
        return bare

    def dataset(self, name, owner):
        bare = self.repo(self.repos / f"{name}.git", {"b.txt": "2"})
        (bare / "gl-creator").write_text(owner + "\n")
        return bare

    def adopt(self, *options, src=None, name="run1", owner="alice", check=True):
        return self.cmd("bash", SCRIPT, *options, "--owner", owner,
                        src or self.src, name, check=check)

    def refused(self, why, *options, **kw):
        """The script fails, says why, and leaves everything as it was."""
        before = snapshot(self.repos), snapshot(self.www), snapshot(self.tmp / "old")
        p = self.adopt(*options, check=False, **kw)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn(why, p.stdout)
        self.assertEqual(before, (snapshot(self.repos), snapshot(self.www),
                                  snapshot(self.tmp / "old")))
        self.assertFalse((self.home / ".adopt").exists())
        return p.stdout

    # ---- success ----

    def test_adopts(self):
        hook = self.src / "hooks/post-receive"
        hook.write_text("#!/bin/sh\n# old\n")
        (self.src / "gl-perms").write_text("WRITERS mallory\n")
        before = snapshot(self.src)
        out = self.adopt().stdout
        self.assertEqual(snapshot(self.src), before)
        self.assertIn("done:", out)
        self.assertNotIn("note:", out)
        new = self.repos / "run1.git"
        self.assertEqual((new / "gl-creator").read_text(), "alice\n")
        self.assertFalse((new / "gl-perms").exists())
        self.assertEqual((new / "annex/objects/f87/4d5/KEY/KEY").read_text(), "content")
        self.assertIn("# old", (new / "hooks-before-adoption/post-receive").read_text())
        self.assertNotIn("# old", (new / "hooks/post-receive").read_text())
        self.assertIn("(1 file contents checked)", out)
        self.assertEqual((self.www / "run1/a.txt").read_text(), "1\n")
        self.assertFalse((self.home / ".adopt").exists())
        self.assertRegex((self.home / "annex-calls").read_text(), "(?m)^fsck ")

    def test_dry_run_changes_nothing(self):
        before = snapshot(self.repos), snapshot(self.src)
        out = self.adopt("--dry-run").stdout
        self.assertIn("nothing was changed", out)
        self.assertEqual(before, (snapshot(self.repos), snapshot(self.src)))
        self.assertEqual(list(self.www.iterdir()), [])
        self.assertFalse((self.home / ".adopt").exists())
        self.assertFalse((self.home / "annex-calls").exists())

    def test_default_branch(self):
        src = self.annex(self.tmp / "old/m.git", "uuid-m", "master")
        self.adopt(src=src, name="m")         # HEAD says main, which isn't there
        self.assertEqual(self.git("--git-dir", self.repos / "m.git",
                                  "symbolic-ref", "HEAD"), "refs/heads/master")
        src = self.annex(self.tmp / "old/d.git", "uuid-d", "data")
        self.assertIn("data", self.refused("--branch", src=src, name="d"))
        self.refused("no branch 'nope'", "--branch", "nope", src=src, name="d")
        self.adopt("--branch", "data", src=src, name="d")
        self.assertEqual(self.git("--git-dir", self.repos / "d.git",
                                  "symbolic-ref", "HEAD"), "refs/heads/data")

    def test_missing_content_is_only_a_note(self):
        (self.home / "missing").write_text("big.bin\n")
        out = self.adopt().stdout
        self.assertIn("content of 1 file(s)", out)
        self.assertIn("big.bin", out)
        self.assertIn("done:", out)

    # ---- damage ----

    def test_damaged_content(self):
        f = self.src / "annex/objects/f87/4d5/KEY/KEY"
        f.chmod(0o644)
        f.write_text("damaged")
        self.refused("damaged content")

    def test_damaged_history(self):
        blob = self.git("--git-dir", self.src, "rev-parse", "main:a.txt")
        f = self.src / "objects" / blob[:2] / blob[2:]
        f.chmod(0o644)
        f.write_bytes(b"garbage")
        self.refused("git fsck found problems")

    def test_original_changes_while_copying(self):
        (self.home / "changed").touch()       # the stand-in rsync changes it
        p = self.adopt(check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("differs from the original", p.stdout)
        self.assertFalse((self.repos / "run1.git").exists())
        self.assertFalse((self.home / ".adopt").exists())

    def test_failed_setup_is_reported(self):
        (self.home / "broken-setup").touch()
        p = self.adopt(check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("isn't ready", p.stdout)
        # but nobody can push without the server's checks
        for hook in ("update", "post-receive"):
            self.assertTrue(os.access(self.repos / "run1.git/hooks" / hook, os.X_OK))

    def test_needs_the_servers_hooks(self):
        (self.repos / "gitolite-admin.git/hooks/update").unlink()
        self.refused("'update' hook is missing")

    def test_content_check_that_stops_early(self):
        (self.home / "crash").touch()
        out = self.refused("didn't check 1 file content(s), e.g. KEY")
        self.assertIn("code 137", out)
        self.assertIn("out of memory", out)

    def test_content_that_cant_be_read(self):
        (self.home / "unreadable").touch()
        self.assertIn("input/output error",
                      self.refused("didn't check 1 file content(s)"))

    def test_keys_with_special_characters(self):
        name = "URL--http&c%%example.org%a&ab"   # URL--http://example.org/a&b
        d = self.src / "annex/objects/abc/def" / name
        d.mkdir(parents=True)
        (d / name).write_text("x")
        (d / f"{name}.lck").touch()              # not content
        self.assertIn("(2 file contents checked)", self.adopt().stdout)

    def test_without_content(self):
        d = self.src / "annex/objects/f87/4d5/KEY"
        d.chmod(0o755)
        shutil.rmtree(self.src / "annex")
        d.mkdir(parents=True)                    # for the cleanup
        self.assertIn("(0 file contents checked)", self.adopt().stdout)

    # ---- what isn't taken over ----

    def test_settings(self):
        for key, value in (("core.hooksPath", "/old/hooks"),
                           ("extensions.worktreeConfig", "true"),
                           ("annex.freezecontent-command", "evil"),
                           ("annex.tune.objecthash1", "true"),
                           ("remote.s3.annex-externaltype", "evil"),
                           ("url.https://me:secret@host/.insteadOf", "x:"),
                           ("httpshare.enabled", "false")):
            self.git("--git-dir", self.src, "config", key, value)
        (self.src / "config.worktree").write_text("[core]\n\thooksPath = /old\n")
        out = self.adopt().stdout
        new = self.repos / "run1.git"
        self.assertEqual(
            sorted(self.git("config", "--file", new / "config", "--name-only",
                            "--list").split()),
            ["annex.tune.objecthash1", "annex.uuid", "core.bare",
             "core.filemode", "core.repositoryformatversion"])
        self.assertEqual(self.git("--git-dir", new, "rev-parse", "--git-path",
                                  "hooks"), str(new / "hooks"))
        self.assertTrue((self.www / "run1/a.txt").exists())
        for name in ("core.hookspath", "annex.freezecontent-command",
                     "httpshare.enabled", "url.(address).insteadof",
                     "config.worktree"):
            self.assertIn(name, out)
        self.assertNotIn("secret", out)
        old = new / "config-before-adoption"
        self.assertEqual(old.read_text(), (self.src / "config").read_text())
        self.assertEqual(old.stat().st_mode & 0o777, 0o600)

    def test_says_which_copies_stop_counting(self):
        work = self.tmp / "log"
        self.git("clone", "-q", "-b", "git-annex", self.src, work)
        (work / "uuid.log").write_text(
            "uuid-1 old server timestamp=1s\nu-lab lab pc timestamp=1s\n"
            "u-tape tape timestamp=1s\n")
        (work / "trust.log").write_text("u-tape ? timestamp=2s\n")
        self.git("-C", work, "add", "-A")
        self.git("-C", work, "commit", "-qm", "x")
        self.git("-C", work, "push", "-q")
        out = self.adopt("--dry-run").stdout
        self.assertIn("  u-lab  lab pc\n", out)
        self.assertNotIn("tape", out)
        self.assertNotIn("old server", out)
        with (self.tmp / "env").open("a") as f:
            f.write("UNTRUST_NEW_COPIES=false\n")
        self.assertNotIn("lab pc", self.adopt().stdout)

    # ---- sources it can't take ----

    def test_unsuitable_sources(self):
        old = self.tmp / "old"
        self.refused("no folder", src=old / "nope")
        self.refused("not a bare git repository", src=old)
        plain = self.repo(old / "plain.git", {"a": "1"})
        self.refused("not a git-annex repository", src=plain)
        inside = self.annex(self.repos / "x.git", "uuid-x")
        self.refused("already inside", src=inside, name="y")
        lock = self.src / "refs/heads/main.lock"
        lock.touch()
        self.refused("in use")
        lock.unlink()
        link = self.src / "annex/elsewhere"
        link.symlink_to("/etc")
        self.refused("contains a link")
        link.unlink()
        alternates = self.src / "objects/info/alternates"
        alternates.write_text("/elsewhere\n")
        self.refused("borrows objects")
        alternates.unlink()
        self.git("--git-dir", self.src, "config", "include.path", "more")
        self.refused("includes other files")

    def test_same_repository_twice(self):
        self.adopt()
        self.refused("same git-annex UUID", name="again")

    # ---- names and owners ----

    def test_names(self):
        for name in ("../x", "a/../b", "a/./b", "-x", "a b", "a//b", "/a", "a/",
                     "x.git", "x.git/y", ".git", "a/.git"):
            with self.subTest(name):
                self.refused("" if name == "-x" else "invalid dataset name",
                             name=name)
        self.refused("reserved", name="gitolite-admin")
        self.refused("no user 'carol'", owner="carol")
        self.refused("no user 'ali'", owner="ali")
        self.refused("invalid user name", owner="alice@laptop")

    def test_taken_and_nested_names(self):
        self.dataset("run2", "bob")
        self.dataset("group/x", "bob")
        self.refused("already is a dataset", name="run2")
        self.refused("doesn't belong to 'alice'", name="run2/calib")
        self.refused("doesn't belong to 'alice'", name="group")
        self.adopt(name="run2/calib", owner="bob")
        self.assertEqual((self.www / "run2/calib/a.txt").read_text(), "1\n")

    def test_plain_data_on_the_web_side(self):
        (self.www / "photos/2026").mkdir(parents=True)
        (self.www / "photos/a.jpg").write_text("x")
        self.refused("plain data", name="photos")
        self.refused("plain data", name="photos/run1")
        self.git("init", "-q", self.www / "code")
        self.refused("isn't a dataset's web copy", name="code")
        self.refused("isn't a dataset's web copy", name="code/run1")
        (self.www / "linked").symlink_to(self.tmp / "old")
        self.refused("is a link", name="linked/run1")
        (self.www / "empty").mkdir()
        self.adopt(name="empty")

    def test_plain_data_inside_a_web_copy(self):
        """Files of run2 where run2/x/run1 would go: the worker wouldn't
        publish it there, so don't adopt it."""
        self.dataset("run2", "alice")
        co = self.www / "run2"
        self.git("clone", "-q", self.repos / "run2.git", co)
        (co / "x").mkdir()
        (co / "x/f.txt").write_text("x")
        self.refused("plain data", name="run2/x/run1")
        self.adopt(name="run2/run1")


if __name__ == "__main__":
    unittest.main()
