"""Command line interface: tdata COMMAND ..."""

import argparse
import getpass
import sys

from . import __version__
from .core import Tdata, TdataError


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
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
            td.checkout(a.name, a.dir, data=not a.no_data)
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
