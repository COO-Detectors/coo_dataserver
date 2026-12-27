# Review action items

From a security and correctness review on 2026-12-27 (`ff626be` plus the ssh
changes since committed as `9a25cfb` on `fix/ssh-setup-docs`). Each item gives the
behaviour we want, a suggested fix, and checks that show the fix works.
Delete an item when its checks are in the test suite and pass; delete this
file when it's empty.

Items 1-4 are done: special remotes, removing users, where web copies may go,
and the ssh setting. Their checks are in the test suites.

This repo is public: keep descriptions here to the required behaviour.

## How to work through this

1. Read [development](development.md) first. Do one item at a time.
2. Write the check as a test and see it fail, then fix, then see it pass.
   If it passes before the fix, the test or the finding is wrong: find out
   which, and note it here.
3. Run both test layers before committing. A skipped integration test is
   not a pass.
4. Update the docs named in the item.

| Tests | Where | Needs |
|---|---|---|
| Client | `client/tests/test_core.py` (`FakeRunner` records commands) | Python, git |
| Worker | `tests/test_annex_checkout.py` (`WebCopyTest`: `push`, `plain`, `worker`) | bash, perl, git |
| gitolite additions | `tests/test_gitolite_local.py` (stand-ins for gitolite) | bash, perl, git |
| Server | `tests/test_server.py` (numbered checks) | podman, git-annex |

| # | Item | Evidence so far | Status |
|---|---|---|---|
| 5 | Client uses UTF-8 everywhere | reproduced (simulated) | open |
| 6 | Clash message is safe to paste | reproduced | open |
| 7 | `synced/` branch: code and docs agree | reproduced | open |
| 8 | A changed default branch is noticed | reproduced | open |
| 9 | Worker log always belongs to `git` | source reading only | open |
| 10 | Uploaded web pages are isolated | not tested | open |

## Items

### 5. Client uses UTF-8 everywhere

**Want:** folder names, file names and web passwords with any characters
work on Windows.

**Fix:** `encoding="utf-8"` in both subprocess calls in `Runner`.

**Checks:** client: with the locale encoding mocked as cp1252, `dataset_dir`
finds a dataset below `José Á`; a name with `Ω` survives input and output;
`web_password` sends `é` as UTF-8. By hand on Windows: log in on the web
with such a password.

### 6. Clash message is safe to paste

**Want:** a command we tell users to paste does only what it says, whatever
the file is called.

**Fix:** in `_clash_message`, print a command only if the name is made of
ordinary characters. Otherwise name the file, with control characters
escaped, and describe the step in words. Quoting must suit cmd, PowerShell
and sh.

**Checks:** client: ordinary names, including spaces, still give a command;
names with quotes, `$`, backticks, `%` or control characters don't.

### 7. `synced/` branch: code and docs agree

**Want:** one rule. The implementation doc says `synced/<branch>` is used if
newer; `pick_ref` uses it only if `<branch>` doesn't exist.

**Fix:** use `synced/<branch>` if it contains `<branch>`, or correct the
doc. If they have diverged, keep `<branch>`.

**Checks:** worker: one test each for `synced/main` ahead, behind, diverged
and alone.

### 8. A changed default branch is noticed

**Want:** after the bare repo's HEAD changes, the next `all` updates the web
copy.

**Fix:** add `git symbolic-ref HEAD` to `fingerprint`, and raise its version.

**Checks:** worker: push two branches, change HEAD, run `all`: the web copy
has the other branch's files. A second `all` does nothing.

### 9. Worker log always belongs to `git`

**Want:** deleting or rotating the log never stops the hooks.

**Fix:** in `entrypoint.sh`, open the log inside the `as_git` command, not in
root's shell.

**Checks:** server: with a short `RESYNC_INTERVAL`, delete the log and wait
for a pass. The new log belongs to `git`, and a push still updates the web
copy without waiting for the timer (use a long interval for that part).

### 10. Uploaded web pages are isolated

**Want:** a page inside a dataset can't act on other services that share the
server's host name, such as DSM.

**Fix:** serve the web side under its own host name, or send
`Content-Security-Policy: sandbox` from the proxy.

**Checks:** first find out how rclone serves an `.html` file. Server: through
Caddy, such a file has the header, and listings and downloads still work. By
hand on the DiskStation: DSM's proxy sends it too.

**Docs:** deployment (HTTPS).
