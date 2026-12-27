"""Command line interface: tdata COMMAND ..."""

import argparse
import getpass
import sys

from . import __version__
from .core import Tdata, TdataError


def ask_download(what, read=input):
    """Terminal question before a checkout's download."""
    print(what)
    while True:
        try:
            a = read("Continue? [yes / no = file names only / always = "
                     "yes, don't ask again] ").strip().lower()
        except EOFError:
            return "no"
        if a in ("y", "yes"):
            return "yes"
        if a in ("n", "no"):
            return "no"
        if a in ("a", "always"):
            return "always"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    # On Windows, output to a file or pipe can't hold every character: show
    # "?" for those rather than stop halfway.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(
        prog="tdata", description="Share detector test data via git-annex.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-C", dest="folder", metavar="FOLDER",
                   help="dataset folder (default: current folder)")
    sub = p.add_subparsers(dest="cmd")

    c = sub.add_parser("config", help="set the server address")
    c.add_argument("key", choices=["server", "prefix"],
                   help="prefix: optional server folder for datasets")
    c.add_argument("value")
    sub.add_parser("list", help="list datasets on the server")
    c = sub.add_parser("create", help="publish a folder as a new dataset")
    c.add_argument("name")
    c.add_argument("dir", nargs="?")
    c.add_argument("-m", "--message")
    c = sub.add_parser("checkout", help="download a dataset")
    c.add_argument("name")
    c.add_argument("dir", nargs="?")
    c.add_argument("--no-data", action="store_true",
                   help="only file names; use 'get' for content")
    c.add_argument("-y", "--yes", action="store_true",
                   help="don't ask before downloading")
    c.add_argument("--full-copy", metavar="LABEL",
                   help="keep everything and count as a backup (e.g. a DAQ "
                        "machine); needs write access; LABEL names this copy")
    sub.add_parser("pull", help="get the latest version from the server")
    c = sub.add_parser("update", help="send your changes to the server")
    c.add_argument("-m", "--message")
    sub.add_parser("status", help="show local changes and missing files")
    sub.add_parser("web-password",
                   help="set your password for the web/WebDAV side")
    c = sub.add_parser("get", help="download content of some files")
    c.add_argument("paths", nargs="+")
    c = sub.add_parser("drop", help="free local space for some files")
    c.add_argument("paths", nargs="+")
    sub.add_parser("gui", help="open the window")

    a = p.parse_args(argv)
    td = Tdata()
    try:
        if a.cmd in (None, "gui"):
            from .gui import gui
            gui()
        elif a.cmd == "config":
            if a.key == "server":
                td.set_server(a.value)
            else:
                td.r.git("config", "--global", "tdata.prefix", a.value)
        elif a.cmd == "list":
            td.list()
        elif a.cmd == "create":
            td.create(a.name, a.dir, a.message)
        elif a.cmd == "checkout":
            # Ask only when someone can answer; scripts just get the size.
            ask = (None if a.yes or not sys.stdin.isatty()
                   else ask_download)
            if a.full_copy is not None and a.no_data:
                raise TdataError("--full-copy keeps all data; drop --no-data")
            td.checkout(a.name, a.dir, data=not a.no_data, confirm=ask,
                        full_copy=a.full_copy)
        elif a.cmd == "pull":
            td.pull(a.folder)
        elif a.cmd == "update":
            td.update(a.folder, a.message)
        elif a.cmd == "web-password":
            p1 = getpass.getpass("New web password: ")
            if p1 != getpass.getpass("Repeat it: "):
                raise TdataError("passwords do not match")
            td.web_password(p1)
        elif a.cmd == "status":
            td.status(a.folder)
        elif a.cmd == "get":
            td.get(a.paths, a.folder)
        elif a.cmd == "drop":
            td.drop(a.paths, a.folder)
    except TdataError as e:
        print(f"tdata: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
