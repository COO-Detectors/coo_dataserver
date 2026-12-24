"""tdata: a very small front end to git-annex for detector test data.

Users work with four ideas: create a dataset, check it out, pull the latest
version, and update (send) their changes. git and git-annex do the work;
this package only runs them in the right order.

    tdata config server ssh://git@data.example.org:2222
    tdata list
    tdata create NAME [FOLDER]        publish FOLDER (new or with files) as NAME
    tdata checkout NAME [FOLDER] [--no-data]
    tdata pull                        get the latest version from the server
    tdata update [-m MESSAGE]         send your changes to the server
    tdata status
    tdata web-password                set your password for the web/WebDAV side
    tdata get PATH...                 download content of some files
    tdata drop PATH...                free local space (server keeps a copy)
    tdata gui                         open the window (also: no arguments)

Requires Python 3.13+, git, and git-annex on PATH. Standard library only.
Modules: tdata.core (operations), tdata.cli, tdata.gui.
"""

try:
    # Written by setuptools-scm from the git tag when the package is built.
    from ._version import version as __version__
except ImportError:          # running from a source tree that was never built
    __version__ = "0+unknown"
