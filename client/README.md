# coo-tdata: client for the COO data server

`tdata` (command line) and `tdata-gui` (window): create, check out, pull and
update COO detector test datasets without learning git-annex. Both run the
same operations (`tdata.core`).

```bash
pip install "git+https://github.com/COO-Detectors/coo_dataserver.git#subdirectory=client"
tdata config server ssh://git@coo-nas.caltech.edu:2222
tdata list
```

Needs Python 3.13+, plus git and git-annex on PATH. The window needs
Tkinter (Homebrew: `brew install python-tk`).

- Using it: the [user guide](../docs/user-guide.md), including the git and
  git-annex commands each `tdata` command runs.
- How it works: [implementation](../docs/implementation.md#the-client-tdata).
- Tests: `python3 -m unittest discover -s client/tests -v`; see
  [development](../docs/development.md).
