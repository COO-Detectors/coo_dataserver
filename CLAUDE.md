# coo_dataserver

gitolite + git-annex data server (container) and the `tdata` client.

Read before changing code: @docs/development.md (layout, tests, CI,
releases, conventions, open items) and docs/implementation.md (internals).

- Run both test layers before committing: client unit tests, then the
  podman integration test (`python3 -m unittest discover -s tests`).
- Keep the docs split as it is: user guide, admin guide, deployment,
  implementation, development. The README stays short.
- When a `tdata` command changes, update the user guide's "Doing it with
  git and git-annex directly" section.
