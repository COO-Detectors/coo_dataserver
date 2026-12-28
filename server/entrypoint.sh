#!/bin/bash
# Container entrypoint: prepare /data, set up gitolite, run sshd.
#
# Environment:
#   ADMIN_KEY        public key text for the gitolite admin (first start only)
#   ADMIN_KEY_FILE   or a path to that key inside the container, e.g.
#                    /data/admin.pub
#   ADMIN_NAME       gitolite name for that key (default: admin)
#   GIT_UID/GIT_GID  remap the git user's uid/gid to match host ownership
#   SHARE_DEFAULT    true/false: publish a checkout for repos without an
#                    explicit 'config httpshare.enabled' (default: true)
#   UNTRUST_NEW_COPIES  true/false: mark copies of a dataset that appear
#                    with no trust setting as untrusted (default: true); see
#                    /usr/local/bin/annex-untrust-new
#   DROP_UNUSED_INTERVAL  seconds between removals of old content from each
#                    web checkout, 0 = never (default: 86400 = daily)
#   RESYNC_INTERVAL  seconds between checks of all repos for changes the
#                    hooks missed, e.g. 'git annex copy --to' without a push;
#                    0 = off (default: 600). Unchanged repos cost very little.
#   DOMAIN / WEB_URL public web address (WEB_URL defaults to https://DOMAIN);
#                    used in the "HTTP only" message for plain folders
#   GITOLITE_MANAGE_RC  1 = install the image's gitolite.rc at every start
#                    (default); 0 = keep an edited /data/git/.gitolite.rc
set -euo pipefail

DATA=/data
GIT_HOME=$DATA/git
WWW_ROOT=$DATA/www
KEY_DIR=$DATA/ssh
SHARE=/usr/local/share/coo-dataserver
ENV_FILE=/etc/coo-dataserver.env

log() { echo "entrypoint: $*" >&2; }
as_git() { runuser -u git -- env HOME="$GIT_HOME" "$@"; }
bool() {
    case "${1,,}" in
        1|true|yes|on) echo true ;;
        0|false|no|off|'') echo false ;;
        *) log "invalid boolean '$1'"; exit 1 ;;
    esac
}

log "coo-dataserver ${COO_DATASERVER_VERSION:-dev}"

int() {
    [[ $2 =~ ^[0-9]+$ ]] || { log "$1 must be a number of seconds, got '$2'"; exit 1; }
    echo "$2"
}

# --- uid/gid remap --------------------------------------------------------
if [ -n "${GIT_GID:-}" ] && [ "$(id -g git)" != "$GIT_GID" ]; then
    groupmod -o -g "$GIT_GID" git
fi
if [ -n "${GIT_UID:-}" ] && [ "$(id -u git)" != "$GIT_UID" ]; then
    usermod -o -u "$GIT_UID" git
fi

# --- directories ----------------------------------------------------------
mkdir -p "$GIT_HOME" "$WWW_ROOT" "$KEY_DIR"
chmod 0755 "$DATA" "$WWW_ROOT"
chmod 0750 "$GIT_HOME"
for d in "$GIT_HOME" "$WWW_ROOT"; do
    # Only walk the tree when ownership is actually wrong (first start or
    # uid change); annex stores can be large.
    if [ "$(stat -c %u:%g "$d")" != "$(id -u git):$(id -g git)" ]; then
        log "fixing ownership of $d"
        chown -R git:git "$d"
    fi
done
# The web container mounts only /data/www. Checkouts share (reflink/hard-link) annexed
# content from the repositories; the file is readable through the link
# even though the gitolite home itself is not world-readable.

# --- web password file (gitolite writes it, rclone reads it) -------------
mkdir -p "$DATA/auth"
[ -f "$DATA/auth/htpasswd" ] || install -o git -g git -m 0640 /dev/null "$DATA/auth/htpasswd"
chown -R git:git "$DATA/auth"       # the file too: GIT_UID may have changed
chmod 0750 "$DATA/auth"

# --- ssh host keys --------------------------------------------------------
for t in ed25519 rsa; do
    f=$KEY_DIR/ssh_host_${t}_key
    if [ ! -s "$f" ]; then
        log "generating $t host key"
        # under another name first, so an interruption can't leave half a key
        rm -f "$f.new" "$f.new.pub"
        ssh-keygen -q -t "$t" -N '' -C "coo-dataserver" -f "$f.new"
        mv "$f.new.pub" "$f.pub"
        mv "$f.new" "$f"
    fi
done
chmod 0600 "$KEY_DIR"/ssh_host_*_key
mkdir -p /run/sshd

# --- config for hooks (ssh sessions do not see the container env) ---------
# Public address of the web side, shown to people who try to clone an
# HTTP-only folder.
web_url=${WEB_URL:-https://${DOMAIN:-localhost}}
web_url=${web_url%/}
cat > "$ENV_FILE" <<EOF
WWW_ROOT=$WWW_ROOT
REPO_BASE=$GIT_HOME/repositories
STATE_DIR=$GIT_HOME/.annex-checkout
SHARE_DEFAULT=$(bool "${SHARE_DEFAULT:-true}")
UNTRUST_NEW_COPIES=$(bool "${UNTRUST_NEW_COPIES:-true}")
DROP_UNUSED_INTERVAL=$(int DROP_UNUSED_INTERVAL "${DROP_UNUSED_INTERVAL:-86400}")
WEB_URL=$web_url
EOF
chmod 0644 "$ENV_FILE"

# --- gitolite -------------------------------------------------------------
if [ ! -f "$GIT_HOME/.gitolite.rc" ] || [ "${GITOLITE_MANAGE_RC:-1}" = 1 ]; then
    install -o git -g git -m 0644 "$SHARE/gitolite.rc" "$GIT_HOME/.gitolite.rc"
fi
# Repos created by gitolite get HEAD -> main, which is what tdata pushes.
# (Repos with another default branch work too: HEAD is per repo.)
rm -f "$GIT_HOME/.gitconfig.lock"      # left by a git that was killed
as_git git config --global init.defaultBranch main
as_git git config --global user.name "coo-dataserver"
as_git git config --global user.email "git@localhost"

name=${ADMIN_NAME:-admin}
# Same rule as ukm key names (see FlatKeys.pm).
if ! [[ $name =~ ^[a-z0-9][a-z0-9.-]*$ ]]; then
    log "ADMIN_NAME '$name' must be lowercase letters, digits, '.' or '-'"; exit 1
fi

# A first start can be cut off anywhere (power loss, 'compose down', a bad
# setting). Until everything below is done, the next start does it again.
admin_repo=$GIT_HOME/repositories/gitolite-admin.git
marker=$GIT_HOME/.coo-dataserver-conf-installed
in_admin_repo() { as_git git -C "$admin_repo" cat-file -e "HEAD:$1" 2>/dev/null; }
# Is $1 a repository nothing was ever committed to?
is_empty_repo() {
    [ -d "$1" ] && [ ! -e "$1/packed-refs" ] &&
        [ -z "$(find "$1/refs/heads" -type f 2>/dev/null)" ]
}

if [ -d "$admin_repo" ]; then
    # Left by a git that was killed; none is running now.
    find "$admin_repo" -name '*.lock' -type f -delete
fi

if [ -d "$GIT_HOME/.gitolite" ]; then
    # gitolite refuses to run if it has its folder but not this one.
    as_git mkdir -p "$GIT_HOME/.gitolite/logs"
fi

if [ ! -e "$marker" ] && ! in_admin_repo conf/roles.conf; then
    key=${ADMIN_KEY:-}
    if [ -z "$key" ] && [ -n "${ADMIN_KEY_FILE:-}" ]; then
        if ! key=$(cat "$ADMIN_KEY_FILE"); then
            log "can't read ADMIN_KEY_FILE '$ADMIN_KEY_FILE': it must be a path inside the container, e.g. /data/admin.pub for data/admin.pub"
            exit 1
        fi
    fi
    # gitolite ignores a key file that isn't exactly one line, which would
    # lock the admin out; drop CRs and blank lines (a trailing newline from
    # a .pub file, a Windows paste) and insist on a single key.
    key=$(printf '%s\n' "$key" | tr -d '\r' | grep -v '^[[:space:]]*$' || true)
    if [ -n "$key" ]; then
        if [ "$(printf '%s\n' "$key" | wc -l)" -ne 1 ]; then
            log "ADMIN_KEY must be a single ssh public key (one line)"
            exit 1
        fi
        tmp=$(mktemp -d)
        printf '%s\n' "$key" > "$tmp/$name.pub"
        # Later starts don't read the key again, so a bad one would lock
        # the admin out.
        if ! ssh-keygen -l -f "$tmp/$name.pub" >/dev/null 2>&1; then
            log "ADMIN_KEY isn't a valid ssh public key (one line, like 'ssh-ed25519 AAAA... you@laptop')"
            exit 1
        fi
        if [ -d "$GIT_HOME/.gitolite" ] &&
           { [ ! -d "$admin_repo" ] || is_empty_repo "$admin_repo"; }; then
            log "starting an interrupted first start again"
            rm -rf "$admin_repo" "$GIT_HOME/.gitolite/conf"
        fi
        chown -R git:git "$tmp"
        log "initialising gitolite with admin '$name'"
        as_git gitolite setup -pk "$tmp/$name.pub"
        rm -rf "$tmp"
    elif in_admin_repo "keydir/$name.pub"; then
        as_git gitolite setup       # interrupted, but it has the key already
    else
        log "first start: set ADMIN_KEY (or ADMIN_KEY_FILE) to the admin's ssh public key"
        exit 1
    fi
else
    # Re-installs hooks and authorized_keys, and runs the POST_COMPILE
    # trigger that re-syncs every checkout.
    as_git gitolite setup
fi

# Replace gitolite's sample config (admin repo + 'testing') with ours, once.
# Committed to the admin repo the way gitolite documents for server-side
# changes: clone, commit, 'gitolite push'.
if [ ! -e "$marker" ]; then
    # Already there if only the marker is missing: keep it, it may have been
    # changed since.
    if ! in_admin_repo conf/roles.conf; then
        log "installing initial gitolite.conf"
        tmp=$(as_git mktemp -d)
        as_git git clone -q "$admin_repo" "$tmp/admin"
        for f in gitolite.conf roles.conf; do
            sed "s/@ADMIN@/$name/g" "$SHARE/$f" |
                as_git tee "$tmp/admin/conf/$f" >/dev/null
        done
        as_git git -C "$tmp/admin" add conf
        as_git git -C "$tmp/admin" commit -q -am "Initial config for coo-dataserver"
        as_git sh -c 'cd "$1" && gitolite push -q origin HEAD' _ "$tmp/admin"
        rm -rf "$tmp"
    fi
    if is_empty_repo "$GIT_HOME/repositories/testing.git"; then
        rm -rf "$GIT_HOME/repositories/testing.git"
    fi
    as_git touch "$marker"
fi

# --- optional periodic full re-sync ---------------------------------------
interval=$(int RESYNC_INTERVAL "${RESYNC_INTERVAL:-600}")
if [ "$interval" -gt 0 ]; then
    log "checking all repos for missed changes every ${interval}s"
    (
        while sleep "$interval"; do
            # The git user's shell opens the log: if it was deleted, one made
            # by root would stop the hooks, which write to it too.
            as_git sh -c 'mkdir -p "$HOME/.annex-checkout" &&
                exec /usr/local/bin/annex-checkout all \
                    >> "$HOME/.annex-checkout/log" 2>&1' || true
        done
    ) &
fi

log "starting sshd"
exec /usr/sbin/sshd -D -e
