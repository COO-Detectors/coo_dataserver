"""End-to-end test of the server image, compose file and tdata client.

Needs podman (with 'podman compose' or podman-compose), git, git-annex and
ssh-keygen on this machine; skipped otherwise. From the repo root:

    python3 -m unittest discover -s tests -v

It builds the image as localhost/coo-dataserver:test, copies compose.yaml
into a temporary folder, starts all its services on free ports with
throwaway keys, runs the checks in order, then removes everything. The
web side is checked both through the bundled Caddy (--profile caddy) and
directly on the localhost port, as a reverse proxy would reach it.

Settings (environment):
    COO_TEST_SKIP_BUILD=1   use the existing localhost/coo-dataserver:test
    COO_TEST_KEEP=1         leave containers and data for a look afterwards
    COO_COMPOSE="..."       compose command (default: podman-compose,
                            falling back to podman compose)

The tests share one server and run in name order (test_01, test_02, ...):
later ones build on earlier ones, like a real user session would.
"""

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CLIENT_SRC = REPO / "client" / "src"
IMAGE = "localhost/coo-dataserver:test"
WEB_URL = "https://coo-test.example:4443"   # as a reverse proxy would publish
WEB_PASSWORD = "integration-test-pw-1"

S = None        # the running server (set up once for the module)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(args, check=True, **kw):
    kw.setdefault("stdout", subprocess.PIPE)
    kw.setdefault("stderr", subprocess.STDOUT)
    kw.setdefault("text", True)
    if kw.get("input") is None:
        # Never the tester's terminal: tdata would ask questions there that
        # nobody sees, because the output is captured.
        kw.pop("input", None)
        kw.setdefault("stdin", subprocess.DEVNULL)
    p = subprocess.run(args, **kw)
    if check and p.returncode != 0:
        raise AssertionError(f"command failed ({p.returncode}): "
                             f"{' '.join(map(str, args))}\n{p.stdout}")
    return p


def wait_for(fn, timeout=60, what="condition"):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            r = fn()
            if r:
                return r
        except Exception as e:      # keep polling; report the last error
            last = e
        time.sleep(1)
    raise AssertionError(f"timed out waiting for {what}: {last}")


def compose_cmd():
    if os.environ.get("COO_COMPOSE"):
        return shlex.split(os.environ["COO_COMPOSE"])
    # podman-compose talks to podman directly; 'podman compose' may hand
    # off to docker-compose, which needs the podman API socket running.
    if shutil.which("podman-compose"):
        return ["podman-compose"]
    if run(["podman", "compose", "version"], check=False).returncode == 0:
        return ["podman", "compose"]
    raise unittest.SkipTest("no 'podman compose' or podman-compose")


class User:
    """A test user: own key, own HOME (git identity, tdata settings)."""

    def __init__(self, server, name):
        self.s, self.name = server, name
        self.home = server.tmp / "home" / name
        self.home.mkdir(parents=True)
        self.key = server.tmp / "keys" / name
        run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
             f"{name}-test", "-f", str(self.key)])
        self.ssh_cmd = [
            "ssh", "-F", "/dev/null", "-i", str(self.key),
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", f"UserKnownHostsFile={server.tmp / 'known_hosts'}",
            "-o", "StrictHostKeyChecking=accept-new"]
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("GIT_", "SSH_AUTH_SOCK"))}
        self.env.update(HOME=str(self.home),
                        GIT_SSH_COMMAND=" ".join(map(shlex.quote, self.ssh_cmd)),
                        GIT_ANNEX_USE_GIT_SSH="1",   # as tdata sets it
                        PYTHONPATH=str(CLIENT_SRC),
                        XDG_CONFIG_HOME=str(self.home / ".config"))
        self.git("config", "--global", "user.name", name)
        self.git("config", "--global", "user.email", f"{name}@test")

    @property
    def pub(self):
        return self.key.with_suffix(".pub").read_text()

    def ssh(self, *command, input=None, check=True):
        return run(self.ssh_cmd + ["-p", str(self.s.ssh_port),
                                   "git@localhost", *command],
                   check=check, input=input, env=self.env)

    def git(self, *args, cwd=None, check=True):
        return run(["git", *args], cwd=cwd or self.home, check=check,
                   env=self.env)

    def tdata(self, *args, cwd=None, check=True):
        return run([sys.executable, "-m", "tdata", *args],
                   cwd=cwd or self.home, check=check, env=self.env)

    def path(self, *parts):
        return self.home.joinpath(*parts)


class Server:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="coo-dataserver-test-"))
        (self.tmp / "keys").mkdir()
        self.project = "cootest" + self.tmp.name.rsplit("-", 1)[-1].lower()
        self.ssh_port, self.https_port, self.http_port, self.web_port = (
            free_port(), free_port(), free_port(), free_port())
        self.compose = compose_cmd()
        self.env = None         # set once there is something to stop
        self.users = {}

    # -- lifecycle --

    def start(self):
        if not os.environ.get("COO_TEST_SKIP_BUILD"):
            self.version = run(["git", "-C", str(REPO), "describe", "--tags",
                                "--always", "--dirty"]).stdout.strip()
            run(["podman", "build", "-q", "-t", IMAGE,
                 "--build-arg", f"VERSION={self.version}", str(REPO)])
        # The real compose file, pointed at the image built above instead
        # of the released one.
        text = (REPO / "compose.yaml").read_text()
        text, n = re.subn(r"image: ghcr\.io/coo-detectors/coo_dataserver:\S+",
                          f"image: {IMAGE}", text)
        assert n == 1, "compose.yaml: server image line not found"
        (self.tmp / "compose.yaml").write_text(text)
        (self.tmp / "server").mkdir()
        for f in ("Caddyfile", "Caddyfile.web"):
            shutil.copy(REPO / "server" / f, self.tmp / "server")
        for d in ("www", "auth", "caddy"):
            (self.tmp / "data" / d).mkdir(parents=True)

        self.admin = self.user("admin")
        # the key from a file; FirstStartTest uses ADMIN_KEY
        (self.tmp / "data" / "admin.pub").write_text(self.admin.pub)
        self.env = dict(os.environ, ADMIN_NAME="admin", ADMIN_KEY="",
                        ADMIN_KEY_FILE="/data/admin.pub",
                        DOMAIN="localhost", WEB_URL=WEB_URL,
                        WEB_PORT=str(self.web_port),
                        SSH_PORT=str(self.ssh_port),
                        HTTP_PORT=str(self.http_port),
                        HTTPS_PORT=str(self.https_port))
        self.compose_run("up", "-d")
        try:
            wait_for(lambda: self.admin.ssh("info", check=False).returncode
                     == 0, 90, "the gitolite container to accept ssh")
        except AssertionError as e:
            ssh = self.admin.ssh("info", check=False).stdout
            raise AssertionError(f"{e}\nssh: {ssh}\n"
                                 f"server: {self.logs()}") from None
        wait_for(lambda: self.web("/", auth=None)[0] == 401,
                 60, "Caddy and rclone to answer")

    def stop(self):
        if os.environ.get("COO_TEST_KEEP"):
            print(f"\nkept: {self.tmp} (compose project {self.project})")
            return
        if self.env:            # None if the image build failed
            self.compose_run("down", check=False)
        # Files written by the containers belong to mapped user ids.
        run(["podman", "unshare", "rm", "-rf", str(self.tmp)], check=False)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def compose_run(self, *args, check=True):
        return run(self.compose + ["-p", self.project, "--profile", "caddy",
                                   *args], cwd=self.tmp,
                   env=self.env, check=check)

    def user(self, name):
        self.users[name] = u = User(self, name)
        u.tdata("config", "server", f"ssh://git@localhost:{self.ssh_port}")
        return u

    # -- inside the gitolite container --

    def container(self, service="gitolite"):
        out = run(["podman", "ps", "-q",
                   "--filter", f"label=com.docker.compose.project={self.project}",
                   "--filter", f"label=com.docker.compose.service={service}"]).stdout
        return out.split()[0]

    def logs(self, service="gitolite"):
        """The end of a service's log, also if its container has stopped."""
        names = run(["podman", "ps", "-aq",
                     "--filter", f"label=com.docker.compose.project={self.project}",
                     "--filter", f"label=com.docker.compose.service={service}"],
                    check=False).stdout.split()
        if not names:
            return "(no container)"
        return run(["podman", "logs", "--tail", "60", names[0]],
                   check=False).stdout

    def exec(self, *command, check=True):
        return run(["podman", "exec", "-u", "git", self.container(), *command],
                   check=check)

    def server_git(self, repo, *args):
        return self.exec("git", "-C", f"/data/git/repositories/{repo}.git",
                         *args).stdout

    def annex_reachable(self, user, repo):
        """Can this user reach the dataset's git-annex side over ssh?"""
        uuid = self.server_git(repo, "config", "annex.uuid").strip()
        out = user.ssh(f"git-annex-shell 'configlist' '/{repo}'",
                       check=False).stdout
        return bool(uuid) and f"annex.uuid={uuid}" in out

    def trust(self, repo):
        """{uuid: level} from the server's trust.log: 0 = untrusted,
        ? = semitrusted, 1 = trusted, X = dead (latest entry wins)."""
        p = self.exec("git", "-C", f"/data/git/repositories/{repo}.git",
                      "show", "git-annex:trust.log", check=False)
        latest = {}
        for line in p.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[2].startswith("timestamp="):
                ts = float(parts[2][10:].rstrip("s"))
                if parts[0] not in latest or ts >= latest[parts[0]][0]:
                    latest[parts[0]] = (ts, parts[1])
        return {u: lvl for u, (_, lvl) in latest.items()}

    # -- web side --

    def web(self, path, auth=(None, None), method="GET", direct=False):
        """(status, body bytes, headers) for an HTTPS request to Caddy, or
        with direct=True a plain HTTP one to the localhost port."""
        if auth == (None, None):
            auth = ("alice", WEB_PASSWORD)
        base = (f"http://127.0.0.1:{self.web_port}" if direct
                else f"https://localhost:{self.https_port}")
        req = urllib.request.Request(base + path, method=method)
        if auth:
            token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
            req.add_header("Authorization", "Basic " + token)
        if method == "PROPFIND":
            req.add_header("Depth", "1")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE      # Caddy's local CA for "localhost"
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=10) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers


def setUpModule():
    global S
    if os.environ.get("COO_SKIP_INTEGRATION"):
        raise unittest.SkipTest("COO_SKIP_INTEGRATION is set")
    for tool in ("podman", "git", "ssh", "ssh-keygen"):
        if not shutil.which(tool):
            raise unittest.SkipTest(f"{tool} is not installed")
    if run(["git", "annex", "version"], check=False).returncode != 0:
        raise unittest.SkipTest("git-annex is not installed")
    S = Server()
    try:
        S.start()
    except BaseException:
        S.stop()
        raise


def tearDownModule():
    if S:
        S.stop()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# Stands in for gitolite in FirstStartTest: stops the first start at $FAIL_AT.
GITOLITE_CUT_OFF = """#!/bin/sh
real() { /usr/bin/gitolite "$@"; }
admin=$HOME/repositories/gitolite-admin.git
case "$FAIL_AT:$1" in
    half-made:setup)            # folders, but no repository in them yet
        mkdir -p "$admin" "$HOME/.gitolite/conf"
        : > "$HOME/.gitolite/conf/gitolite.conf"; exit 9 ;;
    after-setup:setup)          # gitolite's sample config
        real "$@"; exit 9 ;;
    killed-git:push)            # git's lock files left behind
        touch "$admin/index.lock" "$HOME/.gitconfig.lock"; exit 9 ;;
    after-push:push)            # our config is in, but not marked as done
        real "$@"; exit 9 ;;
esac
real "$@"
"""


class FirstStartTest(unittest.TestCase):
    """The server container on its own, with fresh data each time."""

    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix="first-", dir=S.tmp))
        self.name = f"{S.project}-{self.data.name}".lower()
        self.port = free_port()
        self.addCleanup(self.stop)

    def podman_run(self, *options, key=None, **env):
        env.setdefault("ADMIN_KEY", S.admin.pub if key is None else key)
        args = [f"--env={k}={v}" for k, v in env.items()]
        return run(["podman", "run", "--name", self.name,
                    "-v", f"{self.data}:/data:z",
                    "-p", f"127.0.0.1:{self.port}:22", *options, *args, IMAGE],
                   check=False)

    def stop(self):
        run(["podman", "rm", "-f", "-t", "2", self.name], check=False)

    def ssh(self, *command, input=None):
        # Each fresh server has its own host key: don't remember any (ssh
        # uses the first value given for an option).
        ssh, *options = S.admin.ssh_cmd
        return run([ssh, "-o", "UserKnownHostsFile=/dev/null", *options,
                    "-p", str(self.port), "git@127.0.0.1", *command],
                   check=False, input=input, env=S.admin.env)

    def start(self, **env):
        p = self.podman_run("-d", **env)
        self.assertEqual(p.returncode, 0, p.stdout)
        try:
            wait_for(lambda: "hello admin," in self.ssh("info").stdout, 40,
                     "the admin to get in")
        except AssertionError as e:
            logs = run(["podman", "logs", self.name], check=False).stdout
            raise AssertionError(f"{e}\nssh: {self.ssh('info').stdout}\n"
                                 f"server: {logs}") from None

    def test_interrupted_first_start(self):
        fake = S.tmp / "gitolite-cut-off"
        fake.write_text(GITOLITE_CUT_OFF)
        fake.chmod(0o755)
        for step in ("half-made", "after-setup", "killed-git", "after-push"):
            with self.subTest(step=step):
                self.stop()         # left over if the step before failed
                self.data = Path(tempfile.mkdtemp(prefix="cut-", dir=S.tmp))
                p = self.podman_run(
                    "-v", f"{fake}:/usr/local/bin/gitolite:ro,z", FAIL_AT=step)
                self.stop()
                self.assertEqual(p.returncode, 9, p.stdout)
                self.start()
                # our config, not gitolite's sample
                self.assertRegex(self.ssh("roles").stdout, r"creators\s+admin")
                self.assertNotIn("testing", self.ssh("info").stdout)
                self.stop()

    def test_bad_admin_key_is_refused(self):
        for key, message in (("", "set ADMIN_KEY"),
                             ("ssh-ed25519 AAAA... you@laptop", "valid ssh")):
            with self.subTest(key=key):
                p = self.podman_run(key=key)
                self.stop()
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(message, p.stdout)
        p = self.podman_run(key="", ADMIN_KEY_FILE="/home/me/key.pub")
        self.stop()
        self.assertIn("path inside the container", p.stdout)
        self.start()                # nothing is left behind by those

    def test_changed_git_uid(self):
        self.start()
        self.ssh("roles", "add", "carol", "uploaders")
        self.assertEqual(
            self.ssh("htpasswd", input=WEB_PASSWORD + "\n").returncode, 0)
        self.stop()
        # as after a restore that missed the hidden marker file: the
        # server's config must not be replaced by the initial one
        run(["podman", "unshare", "rm",
             str(self.data / "git" / ".coo-dataserver-conf-installed")])
        self.start(GIT_UID="1234", GIT_GID="1234", key="")

        def line():
            return run(["podman", "exec", self.name, "cat",
                        "/data/auth/htpasswd"]).stdout
        before = line()
        p = self.ssh("htpasswd", input=WEB_PASSWORD + "-new\n")
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertTrue(line().startswith("admin:$2y$"))
        self.assertNotEqual(line(), before)
        self.assertRegex(self.ssh("roles").stdout, r"uploaders\s+admin carol")

    def test_deleted_worker_log(self):
        """The timer makes a new one, which the hooks can write to."""
        self.start(RESYNC_INTERVAL="2")
        log = "/data/git/.annex-checkout/log"
        run(["podman", "exec", self.name, "rm", "-f", log])

        def owner():
            return run(["podman", "exec", self.name, "stat", "-c", "%U",
                        log]).stdout.strip()
        self.assertEqual(wait_for(owner, 30, "a new log"), "git")


class ServerTest(unittest.TestCase):
    maxDiff = None

    # ---- users, keys, roles ----

    def test_01_admin_can_log_in(self):
        self.assertIn("hello admin,", S.admin.ssh("info").stdout)

    def test_01b_image_reports_version(self):
        version = getattr(S, "version", None)
        if not version:
            self.skipTest("image not built by this run (COO_TEST_SKIP_BUILD)")
        logs = run(["podman", "logs", S.container()]).stdout
        self.assertIn(f"coo-dataserver {version}", logs)
        label = run(["podman", "image", "inspect", "--format",
                     '{{index .Labels "org.opencontainers.image.version"}}',
                     IMAGE]).stdout.strip()
        self.assertEqual(label, version)

    def test_02_ukm_adds_users(self):
        for name in ("alice", "bob", "carol"):
            u = S.user(name)
            S.admin.ssh("ukm", "add", name, input=u.pub)
            self.assertIn(f"hello {name},", u.ssh("info").stdout)

    def test_03_key_names_must_be_flat(self):
        pub = S.users["carol"].pub
        for bad in ("team/carol", "carol@lap.top", "Carol_X"):
            with self.subTest(name=bad):
                p = S.admin.ssh("ukm", "add", bad, input=pub, check=False)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("is not allowed", p.stdout)
        p = S.users["alice"].ssh("sskm", "add", "@my_laptop",
                                 input=pub, check=False)
        self.assertIn("is not allowed", p.stdout)

    def test_04_only_admin_uses_ukm_and_admin_repo(self):
        alice = S.users["alice"]
        self.assertNotEqual(alice.ssh("ukm", "list", check=False).returncode, 0)
        p = alice.git("ls-remote", f"ssh://git@localhost:{S.ssh_port}/gitolite-admin",
                      check=False)
        self.assertNotEqual(p.returncode, 0)

    def test_04b_remove_user(self):
        """All of a user's keys go, also ones never confirmed."""
        carol = S.users["carol"]
        dave, dave_pc, dave_new = (S.user(x) for x in
                                   ("dave", "dave-pc", "dave-new"))
        dav = S.user("dav")                  # a similar name
        S.admin.ssh("ukm", "add", "dave", input=dave.pub)
        S.admin.ssh("ukm", "add", "dav", input=dav.pub)
        S.admin.ssh("roles", "add", "dave", "uploaders")
        dave.ssh("htpasswd", input=WEB_PASSWORD + "\n")
        # a second key, added and confirmed
        dave.ssh("sskm", "add", "@pc", input=dave_pc.pub)
        p = dave_pc.ssh("info", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("isn't confirmed", p.stdout)
        dave_pc.ssh("sskm", "confirm-add", "@pc")
        self.assertIn("hello dave,", dave_pc.ssh("info").stdout)
        # a third one, not confirmed
        dave.ssh("sskm", "add", "@new", input=dave_new.pub)
        self.assertIn("isn't confirmed",
                      dave_new.ssh("info", check=False).stdout)
        p = carol.ssh("remove-user", "dave", check=False)
        self.assertIn("only admins", p.stdout)
        self.assertIn("hello dave,", dave.ssh("info").stdout)

        S.admin.ssh("remove-user", "dave")
        for u in (dave, dave_pc, dave_new):
            for command in (["info"], ["sskm", "confirm-add", "@new"]):
                p = u.ssh(*command, check=False)
                self.assertIn("Permission denied", p.stdout)
        keys = S.server_git("gitolite-admin", "ls-tree", "-r", "--name-only",
                            "HEAD", "keydir").split()
        self.assertEqual([k for k in keys if "dave" in k], [])
        self.assertNotIn("dave", S.admin.ssh("roles").stdout)
        self.assertNotIn("dave:", S.exec("cat", "/data/auth/htpasswd").stdout)
        self.assertIn("hello dav,", dav.ssh("info").stdout)

    def test_05_create_needs_creator_role(self):
        alice = S.users["alice"]
        d = alice.path("run7")
        d.mkdir()
        (d / "big.bin").write_bytes(os.urandom(300_000))
        (d / "notes.txt").write_text("cosmic run 7\n")
        p = alice.tdata("create", "run7", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("roles add alice creators", p.stdout)
        self.assertFalse(d.joinpath(".git").exists())

    def test_06_roles(self):
        alice = S.users["alice"]
        self.assertRegex(alice.ssh("roles").stdout, r"creators\s+admin")
        p = alice.ssh("roles", "add", "alice", "creators", check=False)
        self.assertIn("only admins can change roles", p.stdout)
        S.admin.ssh("roles", "add", "alice", "creators")
        out = S.admin.ssh("roles", "add", "carol", "uploaders").stdout
        self.assertRegex(out, r"creators\s+admin alice")
        self.assertRegex(out, r"uploaders\s+admin carol")
        # a '.' in a name is just a '.': j-smith keeps the role
        for name in ("j.smith", "j-smith"):
            S.admin.ssh("roles", "add", name, "uploaders")
        out = S.admin.ssh("roles", "del", "j.smith", "uploaders").stdout
        self.assertRegex(out, r"(?m)^uploaders\s+admin carol j-smith\s*$")
        S.admin.ssh("roles", "del", "j-smith", "uploaders")
        p = S.admin.ssh("roles", "add", "alice", "wizards", check=False)
        self.assertIn("unknown role", p.stdout)

    # ---- datasets ----

    def test_07_creator_creates(self):
        alice = S.users["alice"]
        alice.tdata("create", "run7")
        self.assertIn("read/write  run7", alice.tdata("list").stdout)
        self.assertIn("big.bin", S.server_git("run7", "ls-tree", "-r",
                                              "--name-only", "main"))
        self.assertEqual(S.server_git("run7", "symbolic-ref", "HEAD").strip(),
                         "refs/heads/main")
        # the original's description names the user, not user@host:path
        uuids = S.server_git("run7", "show", "git-annex:uuid.log")
        self.assertIn("alice's original copy", uuids)
        self.assertNotIn(socket.gethostname() + ":", uuids)
        # only the server counts: the original was untrusted by the server
        orig = S.users["alice"].git("config", "annex.uuid",
                                    cwd=S.users["alice"].path("run7")).stdout.strip()
        self.assertEqual(S.trust("run7").get(orig), "0")
        self.assertIn("* -text", alice.path("run7", ".gitattributes").read_text())

    def test_07b_create_refuses_existing_datasets(self):
        alice = S.users["alice"]
        d = alice.path("other")
        d.mkdir()
        (d / "x.txt").write_text("x\n")
        p = alice.tdata("create", "run7", "other", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("there already is a dataset 'run7'", p.stdout)
        self.assertEqual([x.name for x in d.iterdir()], ["x.txt"])

    def test_07c_interrupted_create_continues(self):
        """Cut 'tdata create' off at several steps, then run it again."""
        alice = S.users["alice"]
        # a git-annex that fails at one command, found before the real one
        bin_ = S.tmp / "bin"
        bin_.mkdir()
        fake = bin_ / "git-annex"
        fake.write_text(
            '#!/bin/sh\n'
            '[ "$1" = "$FAIL_AT" ] && { echo "cut off"; exit 1; }\n'
            f'exec {shlex.quote(shutil.which("git-annex"))} "$@"\n')
        fake.chmod(0o755)
        for step in ("wanted", "add", "copy", "sync"):
            with self.subTest(step=step):
                name = f"cut-{step}"
                d = alice.path(name)
                d.mkdir()
                (d / "big.bin").write_bytes(os.urandom(200_000))
                (d / "small.txt").write_text("small\n")
                want = sha(d / "big.bin")
                p = run([sys.executable, "-m", "tdata", "create", name],
                        cwd=alice.home, check=False,
                        env=dict(alice.env, FAIL_AT=step,
                                 PATH=f"{bin_}:{os.environ['PATH']}"))
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("cut off", p.stdout)
                self.assertIn("run the same 'tdata create' again", p.stdout)
                self.assertIn("'tdata create' was interrupted",
                              alice.tdata("-C", name, "status").stdout)
                alice.tdata("create", name)
                self.assertNotIn("interrupted",
                                 alice.tdata("-C", name, "status").stdout)
                S.users["bob"].tdata("checkout", name)
                b = S.users["bob"].path(name)
                self.assertEqual(sha(b / "big.bin"), want)
                self.assertEqual((b / "small.txt").read_text(), "small\n")
                # done: a second create is refused again
                p = alice.tdata("create", name, check=False)
                self.assertIn("already a git repository", p.stdout)

    def test_07d_create_with_its_own_gitattributes(self):
        alice = S.users["alice"]
        d = alice.path("attrs")
        d.mkdir()
        (d / ".gitattributes").write_text(
            "* text=auto\n*.csv annex.largefiles=nothing\n")
        (d / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
        (d / "big.csv").write_bytes(b"1,2,3\n" * 20_000)
        (d / "big.bin").write_bytes(os.urandom(100_000))
        alice.tdata("create", "attrs")
        # byte for byte, although the folder asked for text=auto
        self.assertEqual(S.server_git("attrs", "cat-file", "-s",
                                      "main:crlf.txt").strip(), "10")
        # the folder's own size rule still counts; ours covers the rest
        self.assertEqual(S.server_git("attrs", "cat-file", "-s",
                                      "main:big.csv").strip(), "120000")
        self.assertLess(int(S.server_git("attrs", "cat-file", "-s",
                                         "main:big.bin")), 1000)

    def test_07e_repositories_inside_the_folder(self):
        """git stores only a pointer to a repository inside another one;
        create and update must not claim its files were sent."""
        alice = S.users["alice"]
        d = alice.path("outer")

        def inner(name):
            (d / name).mkdir(parents=True)
            (d / name / "f.txt").write_text("f\n")
            alice.git("init", "-q", cwd=d / name)
            alice.git("add", ".", cwd=d / name)
            alice.git("commit", "-q", "-m", "x", cwd=d / name)

        inner("sub/my code")
        p = alice.tdata("create", "outer", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("sub/my code", p.stdout)
        self.assertEqual([x.name for x in d.iterdir()], ["sub"])
        # left out on purpose: fine
        (d / ".gitignore").write_text("my code/\n")
        alice.tdata("create", "outer")
        self.assertNotIn("my code", S.server_git(
            "outer", "ls-tree", "-r", "--name-only", "main"))
        # one that turns up later
        inner("later")
        (d / "new.txt").write_text("new\n")
        p = alice.tdata("-C", "outer", "update", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertRegex(p.stdout, r"(?m)^  later$")
        self.assertIn("?? new.txt", alice.git("status", "--short",
                                              cwd=d).stdout)
        (d / "later").rename(alice.path("later-moved"))
        alice.tdata("-C", "outer", "update")
        self.assertIn("new.txt", S.server_git(
            "outer", "ls-tree", "-r", "--name-only", "main"))

    def test_08_checkout_is_private_and_untrusted(self):
        bob = S.users["bob"]
        bob.tdata("checkout", "run7")
        d = bob.path("run7")
        self.assertEqual(sha(d / "big.bin"), sha(S.users["alice"].path("run7", "big.bin")))
        self.assertEqual(bob.git("config", "annex.private", cwd=d).stdout.strip(), "true")
        self.assertRegex(bob.git("annex", "info", "--fast", "here", cwd=d).stdout,
                         r"trust:\s+untrusted")
        uuid = bob.git("config", "annex.uuid", cwd=d).stdout.strip()
        self.assertNotIn(uuid, S.server_git("run7", "show", "git-annex:uuid.log"))
        self.assertIn("read only (as 'bob')",
                      bob.tdata("-C", "run7", "status").stdout)

    def test_09_reader_cannot_update(self):
        bob = S.users["bob"]
        d = bob.path("run7")
        (d / "bob.txt").write_text("not allowed\n")
        p = bob.tdata("-C", "run7", "update", "-m", "bob", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("can only read run7", p.stdout)
        self.assertEqual(bob.git("log", "-1", "--format=%s", cwd=d).stdout.strip(),
                         "Create dataset run7")       # nothing committed
        bob.git("add", "bob.txt", cwd=d)
        bob.git("commit", "-qm", "raw", cwd=d)
        p = bob.git("push", "origin", "main", cwd=d, check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("DENIED", p.stdout)

    def test_10_uploader_updates_and_creator_pulls(self):
        carol, alice = S.users["carol"], S.users["alice"]
        carol.tdata("checkout", "run7")
        d = carol.path("run7")
        (d / "c.bin").write_bytes(os.urandom(200_000))
        (d / "carol.txt").write_text("calibration\n")
        self.assertIn("read/write", carol.tdata("-C", "run7", "status").stdout)
        carol.tdata("-C", "run7", "update", "-m", "carol")
        alice.tdata("-C", "run7", "pull")
        self.assertEqual(sha(alice.path("run7", "c.bin")), sha(d / "c.bin"))
        self.assertEqual(alice.path("run7", "carol.txt").read_text(), "calibration\n")
        uuid = carol.git("config", "annex.uuid", cwd=d).stdout.strip()
        self.assertNotIn(uuid, S.server_git("run7", "show", "git-annex:uuid.log"))

    def test_10b_pull_keeps_local_edits(self):
        """pull gets updates without committing or losing local edits."""
        carol, alice = S.users["carol"], S.users["alice"]
        theirs, mine = carol.path("run7"), alice.path("run7")
        head = "log", "--format=%s", "origin/main..HEAD"
        (mine / "carol.txt").write_text("alice's edit\n")
        (mine / "local.txt").write_text("not sent yet\n")
        (theirs / "d.txt").write_text("d\n")
        carol.tdata("-C", "run7", "update", "-m", "d")
        alice.tdata("-C", "run7", "pull")
        self.assertEqual((mine / "d.txt").read_text(), "d\n")
        self.assertEqual((mine / "carol.txt").read_text(), "alice's edit\n")
        self.assertEqual(alice.git(*head, cwd=mine).stdout.strip(), "")
        out = alice.tdata("-C", "run7", "status").stdout
        self.assertIn("M carol.txt", out)
        self.assertIn("?? local.txt", out)
        # the same file changed on both sides: stop, and keep the edit
        (theirs / "carol.txt").write_text("calibration 2\n")
        carol.tdata("-C", "run7", "update", "-m", "2")
        p = alice.tdata("-C", "run7", "pull", check=False)
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("You have local changes", p.stdout)
        self.assertEqual((mine / "carol.txt").read_text(), "alice's edit\n")
        alice.git("checkout", "carol.txt", cwd=mine)
        alice.tdata("-C", "run7", "pull")
        self.assertEqual((mine / "carol.txt").read_text(), "calibration 2\n")
        # committed by hand, not sent: status says so until it's sent
        alice.git("add", "local.txt", cwd=mine)
        alice.git("commit", "-qm", "by hand", cwd=mine)
        self.assertIn("not on the server: 1 change",
                      alice.tdata("-C", "run7", "status").stdout)
        alice.tdata("-C", "run7", "update")
        self.assertIn("no local changes",
                      alice.tdata("-C", "run7", "status").stdout)

    def test_10c_drop_and_get_in_a_subfolder(self):
        alice = S.users["alice"]
        d = alice.path("run7")
        sub = d / "sub"
        sub.mkdir()
        data = os.urandom(100_000)
        (sub / "x.bin").write_bytes(data)
        alice.tdata("-C", "run7", "update", "-m", "sub")
        alice.tdata("drop", ".", cwd=sub)
        self.assertFalse((sub / "x.bin").exists())      # a broken link now
        self.assertTrue((d / "big.bin").exists())
        alice.tdata("get", "x.bin", cwd=sub)
        self.assertEqual((sub / "x.bin").read_bytes(), data)

        # dropped files stay dropped when pulling, also if they change
        alice.tdata("drop", "x.bin", cwd=sub)
        other = alice.path("run7-other")
        alice.tdata("checkout", "run7", "run7-other")
        new, fresh = os.urandom(100_000), os.urandom(100_000)
        (other / "sub" / "x.bin").unlink()
        (other / "sub" / "x.bin").write_bytes(new)
        (other / "sub" / "new file.bin").write_bytes(fresh)
        alice.tdata("-C", "run7-other", "update", "-m", "more")
        out = alice.tdata("-C", "run7", "pull").stdout
        self.assertIn("not downloaded: 1 file you dropped", out)
        self.assertFalse((sub / "x.bin").exists())
        self.assertEqual((sub / "new file.bin").read_bytes(), fresh)
        self.assertIn("1 of them dropped here",
                      alice.tdata("-C", "run7", "status").stdout)
        alice.tdata("get", "x.bin", cwd=sub)
        self.assertEqual((sub / "x.bin").read_bytes(), new)
        self.assertNotIn("not downloaded",
                         alice.tdata("-C", "run7", "pull").stdout)

    def test_10d_connection_errors_are_shown(self):
        p = S.user("mallory").tdata("list", check=False)   # key not added
        self.assertEqual(p.returncode, 1)
        self.assertIn("Permission denied", p.stdout)

    def test_10e_pull_on_an_adjusted_branch(self):
        """The same clash as on Windows, where git-annex keeps the files on
        a branch of its own: once it's solved, pull brings everything in."""
        alice, carol = S.users["alice"], S.users["carol"]
        # the later checks work on alice's first copy
        self.addCleanup(alice.tdata, "-C", "run7", "pull")
        alice.tdata("checkout", "run7", "run7-adj")
        carol.tdata("-C", "run7", "pull")
        d, theirs = alice.path("run7-adj"), carol.path("run7")
        alice.git("annex", "adjust", "--unlock", cwd=d)

        def branch():
            return alice.git("symbolic-ref", "--short", "HEAD",
                             cwd=d).stdout.strip()

        def clash(n):
            """carol sends a change to carol.txt and a new file, while
            alice has edited carol.txt."""
            (theirs / "carol.txt").write_text(f"theirs {n}\n")
            (theirs / f"new{n}.txt").write_text("new\n")
            carol.tdata("-C", "run7", "update", "-m", f"clash {n}")
            (d / "carol.txt").write_text(f"mine {n}\n")
            p = alice.tdata("-C", "run7-adj", "pull", check=False)
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("You have local changes", p.stdout)
            self.assertEqual((d / "carol.txt").read_text(), f"mine {n}\n")

        self.assertEqual(branch(), "adjusted/main(unlocked)")
        # pull again after giving up the edit
        clash(1)
        alice.git("checkout", "carol.txt", cwd=d)
        alice.tdata("-C", "run7-adj", "pull")
        self.assertEqual((d / "carol.txt").read_text(), "theirs 1\n")
        self.assertTrue((d / "new1.txt").exists())
        # send something else instead of pulling; a commit made by hand
        # before the clash must survive too
        (d / "hand.txt").write_text("by hand\n")
        alice.git("add", "hand.txt", cwd=d)
        alice.git("commit", "-qm", "by hand", cwd=d)
        clash(2)
        alice.git("checkout", "carol.txt", cwd=d)
        (d / "other.txt").write_text("other\n")
        alice.tdata("-C", "run7-adj", "update", "-m", "other")
        self.assertEqual((d / "carol.txt").read_text(), "theirs 2\n")
        self.assertTrue((d / "new2.txt").exists())
        self.assertEqual(branch(), "adjusted/main(unlocked)")
        self.assertIn("no local changes",
                      alice.tdata("-C", "run7-adj", "status").stdout)
        carol.tdata("-C", "run7", "pull")
        for name in ("hand.txt", "other.txt", "new1.txt", "new2.txt"):
            self.assertTrue((theirs / name).exists(), name)
        self.assertEqual((theirs / "carol.txt").read_text(), "theirs 2\n")

    def test_10f_same_file_changed_by_two_users(self):
        """The second one is told, and nobody else is held up."""
        alice, carol = S.users["alice"], S.users["carol"]
        a, c = alice.path("run7"), carol.path("run7")
        self.addCleanup(alice.tdata, "-C", "run7", "pull")

        def waiting():
            return S.server_git("run7", "for-each-ref", "--no-merged=main",
                                "refs/heads/synced/main").strip()

        (c / "both.txt").write_text("start\n")
        (c / "both.bin").write_bytes(os.urandom(100_000))
        carol.tdata("-C", "run7", "update")
        alice.tdata("-C", "run7", "pull")
        # a small file
        (c / "both.txt").write_text("carol\n")
        carol.tdata("-C", "run7", "update")
        (a / "both.txt").write_text("alice\n")
        for command in ("update", "pull"):
            p = alice.tdata("-C", "run7", command, check=False)
            self.assertEqual(p.returncode, 1, p.stdout)
            self.assertIn("changed both here and on the server:\n  both.txt",
                          p.stdout)
            self.assertEqual((a / "both.txt").read_text(), "alice\n")
            self.assertEqual(alice.git("status", "--short", cwd=a).stdout, "")
        self.assertEqual(waiting(), "")
        carol.tdata("-C", "run7", "pull")
        # do what the message says
        alice.git("checkout", "origin/main", "--", "both.txt", cwd=a)
        alice.tdata("-C", "run7", "update")
        self.assertEqual((a / "both.txt").read_text(), "carol\n")
        (a / "both.txt").write_text("carol and alice\n")
        alice.tdata("-C", "run7", "update")
        carol.tdata("-C", "run7", "pull")
        self.assertEqual((c / "both.txt").read_text(), "carol and alice\n")

        # a big file: git-annex keeps both, and tdata says so
        new = {}
        for user, d in ((carol, c), (alice, a)):
            new[user] = os.urandom(100_000)
            (d / "both.bin").unlink()
            (d / "both.bin").write_bytes(new[user])
            out = user.tdata("-C", "run7", "update").stdout
        self.assertIn("every version was kept", out)
        self.assertIn("  both.variant-", out)
        for user, d in ((carol, c), (alice, a)):
            user.tdata("-C", "run7", "pull")
            self.assertEqual({x.read_bytes() for x in d.glob("both.variant-*")},
                             set(new.values()))

        # somebody using git-annex directly leaves a clash on the server:
        # everybody else can go on
        alice.tdata("checkout", "run7", "run7-direct")
        direct = alice.path("run7-direct")
        (c / "both.txt").write_text("carol 2\n")
        carol.tdata("-C", "run7", "update")
        (direct / "both.txt").write_text("direct\n")
        alice.git("commit", "-qam", "direct", cwd=direct)
        # Newer git-annex leaves the server's synced/main behind; older ones
        # (such as Ubuntu 24.04's) keep it up to date, and then the server
        # refuses the clash. Behind here, so it arrives with any version.
        S.server_git("run7", "update-ref", "refs/heads/synced/main",
                     alice.git("rev-parse", "HEAD~1", cwd=direct).stdout.strip())
        p = alice.git("annex", "sync", "--no-content", cwd=direct, check=False)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertNotEqual(waiting(), "")
        out = alice.tdata("-C", "run7", "pull").stdout
        self.assertIn("are waiting on the server", out)
        self.assertEqual((a / "both.txt").read_text(), "carol 2\n")
        (a / "meanwhile.bin").write_bytes(new[alice][:90_000])
        alice.tdata("-C", "run7", "update")
        carol.tdata("-C", "run7", "pull")
        self.assertEqual((c / "meanwhile.bin").read_bytes(),
                         new[alice][:90_000])
        # they merge it by hand, as in section 11 of the user guide
        alice.git("checkout", "origin/main", "--", "both.txt", cwd=direct)
        alice.git("commit", "-qm", "take the server's version", cwd=direct)
        alice.git("annex", "sync", "--no-content", cwd=direct)
        (direct / "both.txt").write_text("carol 2 and direct\n")
        alice.git("commit", "-qam", "merged", cwd=direct)
        alice.git("annex", "sync", "--no-content", cwd=direct)
        self.assertEqual(waiting(), "")
        out = carol.tdata("-C", "run7", "pull").stdout
        self.assertNotIn("waiting", out)
        self.assertEqual((c / "both.txt").read_text(), "carol 2 and direct\n")

    def test_11_roles_del_revokes_upload(self):
        carol = S.users["carol"]
        S.admin.ssh("roles", "del", "carol", "uploaders")
        carol.path("run7", "carol.txt").write_text("more\n")
        p = carol.tdata("-C", "run7", "update", check=False)
        self.assertIn("can only read run7", p.stdout)

    # ---- web side ----

    def test_12_web_needs_login(self):
        self.assertEqual(S.web("/", auth=None)[0], 401)
        self.assertEqual(S.web("/", auth=("alice", "wrong-password"))[0], 401)
        # no password set yet
        self.assertEqual(S.web("/")[0], 401)

    def test_13_web_password_is_bcrypt(self):
        S.users["alice"].ssh("htpasswd", input=WEB_PASSWORD + "\n")
        line = [x for x in S.exec("cat", "/data/auth/htpasswd").stdout.splitlines()
                if x.startswith("alice:")]
        self.assertTrue(line and line[0].startswith("alice:$2y$"), line)
        wait_for(lambda: S.web("/")[0] == 200, 30, "the new password to work")

    def test_14_web_serves_dataset(self):
        alice = S.users["alice"]
        status, body, headers = S.web("/")
        self.assertIn(b"run7", body)
        self.assertIn("max-age", headers.get("Strict-Transport-Security", ""))
        want = alice.path("run7", "big.bin").read_bytes()
        got = wait_for(lambda: (lambda r: r[1] if r[0] == 200 else None)(
            S.web("/run7/big.bin")), 30, "big.bin on the web")
        self.assertEqual(got, want)

    def test_15_web_hides_git_and_is_read_only(self):
        self.assertEqual(S.web("/run7/.git/config")[0], 404)
        self.assertEqual(S.web("/run7/.gitattributes")[0], 404)
        status, body, _ = S.web("/run7/", method="PROPFIND")
        self.assertEqual(status, 207)
        self.assertIn(b"big.bin", body)
        self.assertNotIn(b".git", body)
        # rclone --read-only refuses writes (its status code varies: 403,
        # 404 or 405); what matters is that nothing changes.
        self.assertGreaterEqual(S.web("/run7/new.txt", method="PUT")[0], 400)
        self.assertGreaterEqual(S.web("/run7/big.bin", method="DELETE")[0], 400)
        self.assertEqual(S.web("/run7/new.txt")[0], 404)
        self.assertEqual(S.web("/run7/big.bin")[0], 200)

    def test_16_copy_to_without_push_reaches_web(self):
        """Content sent by plain 'git annex copy --to' (no sync) still
        appears in the web copy: the post-update-annex hook fires."""
        alice = S.users["alice"]
        d = alice.path("run7")
        data = os.urandom(150_000)
        (d / "late.bin").write_bytes(data)
        alice.git("annex", "add", "late.bin", cwd=d)
        alice.git("commit", "-qm", "late", cwd=d)
        alice.git("push", "-q", "origin", "main", cwd=d)       # names only
        alice.git("annex", "copy", "--to", "origin", "late.bin", cwd=d)
        got = wait_for(lambda: (lambda r: r[1] if r[0] == 200 else None)(
            S.web("/run7/late.bin")), 60, "late.bin on the web")
        self.assertEqual(got, data)

    def test_16b_reverse_proxy_port(self):
        """The plain HTTP port, for a reverse proxy on the same host: same
        logins and content, published on 127.0.0.1 only."""
        self.assertEqual(S.web("/", auth=None, direct=True)[0], 401)
        status, body, _ = S.web("/run7/big.bin", direct=True)
        self.assertEqual(status, 200)
        self.assertEqual(body, S.users["alice"].path("run7", "big.bin").read_bytes())
        ports = run(["podman", "port", S.container("web")]).stdout
        self.assertIn(f"127.0.0.1:{S.web_port}", ports)
        self.assertNotIn("0.0.0.0", ports)
        # rclone itself can't be reached around it
        self.assertEqual(run(["podman", "port", S.container("webdav")]
                             ).stdout.strip(), "")

    def test_16h_web_pages_are_isolated(self):
        S.exec("sh", "-c", "mkdir -p /data/www/pages && cd /data/www/pages && "
                           "echo '<p>hi</p>' > report.html && echo x > a.pdf")
        wait_for(lambda: S.web("/pages/report.html")[0] == 200, 40,
                 "the page on the web")
        # through a reverse proxy such as DSM's (direct), and through Caddy
        for path, direct in (("/pages/report.html", True), ("/pages/", True),
                             ("/pages/report.html", False)):
            status, _, headers = S.web(path, direct=direct)
            self.assertEqual(status, 200)
            policy = headers.get("Content-Security-Policy", "")
            self.assertTrue(policy.startswith("sandbox "), policy)
            self.assertNotIn("allow-same-origin", policy)
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        # browsers don't show PDFs with it, and those can't do any harm
        _, _, headers = S.web("/pages/a.pdf", direct=True)
        self.assertNotIn("Content-Security-Policy", headers)
        self.assertIn("application/pdf", headers.get("Content-Type", ""))
        S.exec("rm", "-r", "/data/www/pages")

    # ---- HTTP-only folders ----

    def test_16c_master_branch_and_underscores(self):
        """A dataset made outside tdata, as existing ones were: underscores
        in its name and its data on master while the server's HEAD says
        main. tdata checkout and the web copy still find the data."""
        alice, bob = S.users["alice"], S.users["bob"]
        d = alice.path("Old_Run_1")
        d.mkdir()
        data = os.urandom(100_000)
        (d / "old.bin").write_bytes(data)
        alice.git("init", "-q", "-b", "master", cwd=d)
        alice.git("annex", "init", "-q", "old", cwd=d)
        alice.git("annex", "add", "-q", "old.bin", cwd=d)
        alice.git("commit", "-qm", "old data", cwd=d)
        alice.git("remote", "add", "origin",
                  f"ssh://git@localhost:{S.ssh_port}/Old_Run_1", cwd=d)
        alice.git("push", "-q", "origin", "master", "git-annex", cwd=d)
        alice.git("annex", "copy", "-q", "--to", "origin", "old.bin", cwd=d)
        self.assertEqual(S.server_git("Old_Run_1", "symbolic-ref", "HEAD")
                         .strip(), "refs/heads/main")       # dangling
        mine = alice.git("config", "annex.uuid", cwd=d).stdout.strip()
        self.assertEqual(S.trust("Old_Run_1").get(mine), "0")  # pushed once, untrusted
        self.assertRegex(bob.tdata("list").stdout, r"read only\s+Old_Run_1")
        out = bob.tdata("checkout", "Old_Run_1").stdout
        # size from git-annex's keys, before any download (no question:
        # stdin isn't a terminal here)
        self.assertIn("this checkout downloads 100.0 kB in 1 file", out)
        self.assertEqual(bob.path("Old_Run_1", "old.bin").read_bytes(), data)
        got = wait_for(lambda: (lambda r: r[1] if r[0] == 200 else None)(
            S.web("/Old_Run_1/old.bin")), 60, "old.bin on the web")
        self.assertEqual(got, data)

    def test_16d_links_cannot_leave_the_dataset(self):
        """rclone follows links (annexed files are links). A link committed
        to a dataset must not expose files outside that dataset."""
        alice = S.users["alice"]
        d = alice.path("links")
        d.mkdir()
        (d / "real.txt").write_text("real\n")
        (d / "inside.txt").symlink_to("real.txt")
        outside = {"passwords.txt": "/auth/htpasswd",
                   "system.txt": "/etc/passwd",
                   "gitconfig.txt": "../run7/.git/config"}
        for name, target in outside.items():
            (d / name).symlink_to(target)
        alice.tdata("create", "links", "links")
        # links within the dataset keep working
        wait_for(lambda: S.web("/links/inside.txt")[1] == b"real\n", 60,
                 "the links dataset on the web")
        for name, target in outside.items():
            with self.subTest(link=target):
                self.assertEqual(S.web(f"/links/{name}")[0], 404)

    def test_16f_unlocked_files_on_the_web(self):
        """A file committed unlocked ('git annex unlock', as the user guide
        says for editing) is served with its content, also next to a link
        that isn't published."""
        alice = S.users["alice"]
        d = alice.path("links")
        for n in (1, 2):                # new, then changed
            data = os.urandom(100_000)
            if n == 2:
                alice.git("annex", "unlock", "edit.bin", cwd=d)
            (d / "edit.bin").write_bytes(data)
            alice.tdata("-C", "links", "update", "-m", f"edit {n}")
            wait_for(lambda: S.web("/links/edit.bin")[1] == data, 60,
                     f"version {n} of edit.bin on the web")

    def test_16e_mistyped_checkout_creates_nothing(self):
        """gitolite can create a repository when a creator merely reads a
        name that doesn't exist; only 'tdata create' (a push) should."""
        alice = S.users["alice"]             # a creator
        p = alice.tdata("checkout", "run7-typo", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertNotEqual(
            S.exec("test", "-e", "/data/git/repositories/run7-typo.git",
                   check=False).returncode, 0,
            "a mistyped checkout created a dataset on the server")

    def test_16g_datasets_cannot_switch_on_special_remotes(self):
        alice, bob = S.users["alice"], S.users["bob"]
        d = alice.path("remotes")
        url = f"ssh://git@localhost:{S.ssh_port}/remotes"
        alice.git("init", "-q", "-b", "main", str(d))
        alice.git("annex", "init", "x", cwd=d)
        # a folder that exists here and in the container
        alice.git("annex", "initremote", "shared", "type=directory",
                  "directory=/tmp", "encryption=none", "autoenable=true",
                  cwd=d)
        (d / "a.txt").write_text("a\n")
        alice.git("add", "a.txt", cwd=d)
        alice.git("commit", "-qm", "x", cwd=d)
        alice.git("push", url, "main", "git-annex", cwd=d)
        wait_for(lambda: S.exec("cat", "/data/www/remotes/a.txt",
                                check=False).stdout == "a\n", 60,
                 "the web copy")
        self.assertIn("name=shared", S.server_git(
            "remotes", "show", "git-annex:remote.log"))
        for folder in ("/data/www/remotes",
                       "/data/git/repositories/remotes.git"):
            config = S.exec("git", "-C", folder, "config", "--list").stdout
            self.assertIn("annex.uuid", config)
            self.assertNotIn("remote.shared", config)
        bob.tdata("checkout", "remotes")
        config = bob.git("config", "--list", cwd=bob.path("remotes")).stdout
        self.assertIn("annex.uuid", config)
        self.assertNotIn("remote.shared", config)

    def test_17_http_only_folder(self):
        alice = S.users["alice"]
        S.exec("sh", "-c", "mkdir -p /data/www/photos && "
                           "echo hi > /data/www/photos/a.txt")
        p = alice.git("clone", f"ssh://git@localhost:{S.ssh_port}/photos",
                      check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("served over HTTPS only", p.stdout)
        self.assertIn(WEB_URL + "/photos/", p.stdout)
        self.assertRegex(alice.tdata("list").stdout, r"web only\s+photos")
        d = alice.path("photos-new")
        d.mkdir()
        (d / "x.txt").write_text("x\n")
        p = alice.tdata("create", "photos", "photos-new", check=False)
        self.assertIn("served over HTTPS only", p.stdout)
        # nor below it
        p = alice.tdata("create", "photos/run1", "photos-new", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("served over HTTPS only", p.stdout)
        self.assertNotEqual(S.exec("test", "-e", "/data/www/photos/run1",
                                   check=False).returncode, 0)
        # rclone caches directory listings for 15 s (--dir-cache-time)
        wait_for(lambda: S.web("/photos/a.txt")[1] == b"hi\n", 40,
                 "photos/a.txt on the web")

    def test_17b_web_copies_leave_other_data_alone(self):
        """The worker only touches web copies it made (details are in
        test_annex_checkout.py; this is the real setup)."""
        alice = S.users["alice"]

        def resync():
            S.exec("annex-checkout", "all", "--force")

        def text(path):
            return S.exec("cat", f"/data/www/{path}", check=False).stdout

        # a git repository inside a plain folder
        S.exec("sh", "-c", "mkdir -p /data/www/photos/code && "
                           "cd /data/www/photos/code && git init -q && "
                           "echo keep > data.txt")
        # a dataset inside another one's name
        d = alice.path("calib")
        d.mkdir()
        (d / "c.txt").write_text("calib\n")
        alice.tdata("create", "run7/calib", "calib")
        wait_for(lambda: text("run7/calib/c.txt") == "calib\n", 60,
                 "the nested dataset's web copy")
        # only run7's owner can do that
        bob = S.users["bob"]
        S.admin.ssh("roles", "add", "bob", "creators")
        d = bob.path("extra")
        d.mkdir()
        (d / "x.txt").write_text("x\n")
        p = bob.tdata("create", "run7/extra", "extra", check=False)
        S.admin.ssh("roles", "del", "bob", "creators")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("belongs to 'alice'", p.stdout)
        self.assertNotEqual(S.exec(
            "test", "-e", "/data/git/repositories/run7/extra.git",
            check=False).returncode, 0)
        # both stay reachable for git-annex, not just for git
        self.assertTrue(S.annex_reachable(alice, "run7"))
        self.assertTrue(S.annex_reachable(alice, "run7/calib"))
        resync()
        self.assertEqual(text("photos/code/data.txt"), "keep\n")
        web = alice.ssh("web-only").stdout      # still listed, run7 isn't
        self.assertIn(f"photos\t{WEB_URL}/photos/", web)
        self.assertNotIn("run7", web)
        self.assertEqual(text("run7/calib/c.txt"), "calib\n")
        self.assertEqual(text("run7/notes.txt"), "cosmic run 7\n")

        # a plain folder named like a dataset that isn't shared
        S.server_git("Old_Run_1", "config", "httpshare.enabled", "false")
        wait_for(lambda: resync() or S.exec(
            "test", "-e", "/data/www/Old_Run_1", check=False).returncode, 60,
            "the web copy to go away")
        S.exec("sh", "-c", "mkdir /data/www/Old_Run_1 && "
                           "echo keep > /data/www/Old_Run_1/a.txt")
        resync()
        self.assertEqual(text("Old_Run_1/a.txt"), "keep\n")
        alice.git("ls-remote",          # the dataset itself still works
                  f"ssh://git@localhost:{S.ssh_port}/Old_Run_1")

    def test_17c_missing_web_content_is_fetched_later(self):
        """The web copy can't read a dataset's content for a while; the next
        re-sync fetches it, although nothing was pushed."""
        alice = S.users["alice"]
        d = alice.path("retry")
        d.mkdir()
        (d / "r.bin").write_bytes(os.urandom(100_000))
        alice.tdata("create", "retry", "retry")
        web = "/data/www/retry"

        def there(path):
            return S.exec("test", "-e", f"{web}/{path}",
                          check=False).returncode == 0

        def resync():
            return S.exec("annex-checkout", "all").stdout

        wait_for(lambda: there("r.bin"), 60, "the web copy")
        S.server_git("retry", "config", "httpshare.enabled", "false")
        wait_for(lambda: (resync(), not there(""))[1], 60, "it to go away")
        objects = "/data/git/repositories/retry.git/annex/objects"
        S.exec("chmod", "000", objects)
        try:
            S.server_git("retry", "config", "httpshare.enabled", "true")
            self.assertIn("no content for 1 file(s), will try again: r.bin",
                          resync())
        finally:
            S.exec("chmod", "755", objects)
        self.assertFalse(there("r.bin"))
        self.assertNotIn("ERROR", resync())
        self.assertTrue(there("r.bin"))

    # ---- GUI (needs Xvfb and Tkinter) ----

    def test_17d_adopt_dataset(self):
        """An existing bare repository becomes a dataset; the original stays
        as it was, and a damaged one is refused."""
        alice = S.users["alice"]
        incoming = S.tmp / "data" / "incoming"
        incoming.mkdir()
        old = incoming / "old.git"
        work = alice.path("old-work")
        alice.git("init", "-q", "--bare", "-b", "main", str(old))
        alice.git("annex", "init", "old server", cwd=old)
        alice.git("clone", "-q", str(old), str(work))
        alice.git("symbolic-ref", "HEAD", "refs/heads/main", cwd=work)
        alice.git("annex", "init", "old laptop", cwd=work)
        (work / "data.bin").write_bytes(os.urandom(150_000))
        alice.git("annex", "add", "data.bin", cwd=work)
        alice.git("commit", "-qm", "old data", cwd=work)
        # the push first: 'copy' adds to the git-annex branch over there
        alice.git("push", "-q", "origin", "main", "git-annex", cwd=work)
        alice.git("annex", "copy", "--to", "origin", cwd=work)
        # settings that aren't taken over
        alice.git("config", "httpshare.enabled", "false", cwd=old)
        alice.git("config", "core.hooksPath", "/nowhere", cwd=old)
        content = [p for p in (old / "annex/objects").rglob("*")
                   if p.is_file() and p.stat().st_size == 150_000]
        self.assertEqual(len(content), 1)

        # the same with one changed byte
        bad = incoming / "bad.git"
        run(["cp", "-a", str(old), str(bad)])
        f = bad / content[0].relative_to(old)
        f.chmod(0o644)
        data = bytearray(f.read_bytes())
        data[1000] ^= 1
        f.write_bytes(data)

        def files(top):
            return {str(p.relative_to(top)): sha(p)
                    for p in top.rglob("*") if p.is_file()}

        def adopt(*args, check=True):
            return run(["podman", "exec", S.container(), "adopt-dataset",
                        *args], check=check)

        before = files(old), files(bad)
        p = adopt("--owner", "alice", "/data/incoming/bad.git", "adopted",
                  check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("damaged content", p.stdout)
        out = adopt("--dry-run", "--owner", "alice", "/data/incoming/old.git",
                    "adopted").stdout
        self.assertIn("nothing was changed", out)
        self.assertRegex(out, "(?m)^  [0-9a-f-]{36}  old laptop")
        for path in ("repositories/adopted.git", ".adopt"):
            self.assertNotEqual(S.exec("test", "-e", f"/data/git/{path}",
                                       check=False).returncode, 0, path)

        out = adopt("--owner", "alice", "/data/incoming/old.git",
                    "adopted").stdout
        self.assertIn("done:", out)
        self.assertIn("(1 file contents checked)", out)
        # as in the admin guide: go on counting that copy
        S.exec("sh", "-c", "cd /data/git/repositories/adopted.git && "
               "git annex semitrust 'old laptop'")
        self.assertEqual(before, (files(old), files(bad)))
        self.assertEqual(S.exec(
            "find", "/data/git/repositories/adopted.git", "!", "-user", "git"
        ).stdout, "")
        want = (work / "data.bin").read_bytes()
        wait_for(lambda: S.web("/adopted/data.bin")[1] == want, 30,
                 "the web copy")

        # from here on it's a dataset like any other
        alice.tdata("checkout", "adopted", "adopted")
        d = alice.path("adopted")
        self.assertEqual(sha(d / "data.bin"), sha(work / "data.bin"))
        (d / "more.txt").write_text("more\n")
        alice.tdata("-C", "adopted", "update", "-m", "more")
        wait_for(lambda: S.web("/adopted/more.txt")[1] == b"more\n", 60,
                 "the update to reach the web copy")
        trust = json.loads(alice.git("annex", "info", "--fast", "--json",
                                     cwd=d).stdout)
        self.assertTrue([r for r in trust["semitrusted repositories"]
                         if "old laptop" in r["description"]], trust)
        p = alice.git("push", "--force", "origin", "HEAD~1:main", cwd=d,
                      check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("DENIED", p.stdout)

    def test_18_gui_greys_buttons(self):
        if not shutil.which("Xvfb"):
            self.skipTest("Xvfb is not installed")
        if run([sys.executable, "-c", "import tkinter"], check=False).returncode:
            self.skipTest("Tkinter is not installed")
        probe = S.tmp / "guiprobe.py"
        probe.write_text(GUI_PROBE)
        xvfb = subprocess.Popen(["Xvfb", "-displayfd", "1", "-screen", "0",
                                 "1024x768x24"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
        try:
            display = ":" + xvfb.stdout.readline().strip()

            def buttons(user, folder):
                env = dict(S.users[user].env, DISPLAY=display)
                out = run([sys.executable, str(probe), str(folder)],
                          env=env).stdout
                return dict(re.findall(r"^BUTTON (\S+) (\w+)$", out, re.M))

            bob = buttons("bob", S.users["bob"].path("run7"))
            self.assertEqual((bob["Create"], bob["Update"]), ("GREY", "GREY"))
            alice = buttons("alice", S.users["alice"].path("run7"))
            self.assertEqual((alice["Create"], alice["Update"]), ("on", "on"))
            self.assertEqual(bob["Checkout"], "on")

            # Create asks first; Cancel leaves the folder as it was
            d = S.users["alice"].path("not-yet")
            d.mkdir()
            (d / "a.txt").write_text("a\n")
            probe.write_text(GUI_CREATE_PROBE)
            out = run([sys.executable, str(probe), str(d)],
                      env=dict(S.users["alice"].env, DISPLAY=display)).stdout
            self.assertIn("QUESTION", out)
            self.assertIn(str(d), out)
            self.assertIn("1 file, 2 bytes", out)
            self.assertIn("cancelled; nothing was changed", out)
            self.assertEqual([x.name for x in d.iterdir()], ["a.txt"])
        finally:
            xvfb.terminate()
            xvfb.wait()
            xvfb.stdout.close()


GUI_PROBE = r'''
# Open tdata's window on FOLDER, wait for the rights check, print button states.
import sys, tkinter as tk
from tkinter import ttk
folder = sys.argv[1]
real = tk.Tk.mainloop
def walk(w):
    yield w
    for c in w.winfo_children():
        yield from walk(c)
def probe(self, n=0):
    for w in walk(self):
        if isinstance(w, ttk.Entry) and w.get().startswith("/"):
            w.delete(0, "end"); w.insert(0, folder)
    def dump():
        for w in walk(self):
            if isinstance(w, ttk.Button):
                print("BUTTON", w.cget("text").rstrip("."),
                      "GREY" if w.instate(["disabled"]) else "on")
        self.destroy()
    self.after(8000, dump)
    real(self)
tk.Tk.mainloop = probe
from tdata.gui import main
main()
'''


GUI_CREATE_PROBE = r'''
# Press Create for FOLDER in tdata's window, print the question, cancel it,
# print the log.
import sys, tkinter as tk
from tkinter import ttk
folder = sys.argv[1]
real = tk.Tk.mainloop
def walk(w):
    yield w
    for c in w.winfo_children():
        yield from walk(c)
def button(top, text):
    return next(w for w in walk(top)
                if isinstance(w, ttk.Button) and w.cget("text") == text)
def probe(self, n=0):
    entries = [w for w in walk(self) if isinstance(w, ttk.Entry)]
    for w, text in ((entries[1], "not-yet"), (entries[2], folder)):
        w.delete(0, "end"); w.insert(0, text)
    self.after(500, button(self, "Create").invoke)
    tries = [0]
    def answer():
        tries[0] += 1
        tops = [w for w in walk(self) if isinstance(w, tk.Toplevel)]
        if not tops:
            return self.after(500, answer) if tries[0] < 60 else self.destroy()
        for w in walk(tops[0]):
            if isinstance(w, ttk.Label):
                print("QUESTION", w.cget("text"))
        button(tops[0], "Cancel").invoke()
        self.after(2000, finish)
    def finish():
        for w in walk(self):
            if isinstance(w, tk.Text):
                print(w.get("1.0", "end"))
        self.destroy()
    self.after(1000, answer)
    real(self)
tk.Tk.mainloop = probe
from tdata.gui import main
main()
'''


class TrustTest(unittest.TestCase):
    """Run after ServerTest (alphabetical): full copies and the append-only
    server, on the run7 dataset ServerTest made."""

    def test_19_full_copy_counts_and_reports_back(self):
        alice, bob = S.users["alice"], S.users["bob"]
        out = alice.tdata("checkout", "run7", "daq", "--full-copy", "daq1").stdout
        self.assertIn("counts as a backup", out)
        d = alice.path("daq")
        uuid = alice.git("config", "annex.uuid", cwd=d).stdout.strip()
        self.assertIn("daq1 (full copy)", S.server_git("run7", "show", "git-annex:uuid.log"))
        self.assertEqual(S.trust("run7").get(uuid), "?")   # left counted
        key = alice.git("annex", "lookupkey", "big.bin", cwd=d).stdout.strip()
        self.assertIn("daq1", S.server_git("run7", "annex", "whereis", f"--key={key}"))
        self.assertIn("full copy, counted", alice.tdata("-C", "daq", "status").stdout)
        # new data reaches the full copy with 'pull', and the server learns it
        o = alice.path("run7")
        (o / "new.bin").write_bytes(os.urandom(120_000))
        alice.tdata("-C", "run7", "update", "-m", "new")
        alice.tdata("-C", "daq", "pull")
        self.assertEqual(sha(d / "new.bin"), sha(o / "new.bin"))
        key = alice.git("annex", "lookupkey", "new.bin", cwd=d).stdout.strip()
        self.assertIn("daq1", S.server_git("run7", "annex", "whereis", f"--key={key}"))
        # readers can't make one (it has to report back)
        p = bob.tdata("checkout", "run7", "bobdaq", "--full-copy", "x", check=False)
        self.assertEqual(p.returncode, 1)
        self.assertIn("needs write access", p.stdout)
        self.assertFalse(bob.path("bobdaq").exists())

    def test_20_server_is_append_only(self):
        alice = S.users["alice"]             # owns run7
        d = alice.path("run7")
        key = alice.git("annex", "lookupkey", "big.bin", cwd=d).stdout.strip()
        # so that the drop below fails because it's refused, not because
        # the server can't be reached
        self.assertTrue(S.annex_reachable(alice, "run7"))
        p = alice.git("annex", "drop", "--from", "origin", "--force", "big.bin",
                      cwd=d, check=False)
        self.assertNotEqual(p.returncode, 0)
        S.server_git("run7", "annex", "contentlocation", key)   # still there
        # history can't be rewound, even by the owner
        p = alice.git("push", "--force", "origin", "main~1:main", cwd=d, check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("DENIED", p.stdout)
        # and gitolite's D (delete a repo) isn't available
        p = alice.ssh("D", "unlock", "run7", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertTrue(S.exec("test", "-d", "/data/git/repositories/run7.git",
                               check=False).returncode == 0)


if __name__ == "__main__":
    unittest.main()
