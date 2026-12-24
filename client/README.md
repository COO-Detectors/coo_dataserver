# coo-tdata: client for the COO data server

A very small front end to git-annex: create, check out, pull and update
detector test datasets without learning git-annex. The command line and the
window run the same operations (`tdata.core`).

```bash
pip install ./client          # from the coo_dataserver repo
tdata config server ssh://git@HOST:2222
tdata checkout NAME
tdata-gui                     # or: tdata gui, or: python -m tdata
```

Users: see the [user guide](../docs/user-guide.md).

Needs Python 3.13+, plus git and git-annex on PATH; see the main README for
installing git-annex on Linux, macOS and Windows. The window needs Tkinter,
which most Pythons include (Homebrew: `brew install python-tk`).
