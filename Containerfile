# COO data server: gitolite + git-annex, with an HTTP-servable checkout of
# every repo. Build from the repo root: podman build -t coo-dataserver .
ARG FEDORA_VERSION=45
FROM registry.fedoraproject.org/fedora-minimal:${FEDORA_VERSION}

# fedora-minimal ships dnf5 on current releases and microdnf on older ones.
RUN pm=$(command -v dnf5 || command -v dnf || command -v microdnf) \
 && "$pm" -y install --setopt=install_weak_deps=0 \
        git-core git-annex gitolite3 openssh-server rsync tini \
        util-linux shadow-utils findutils hostname httpd-tools \
 && "$pm" clean all \
 && rm -f /etc/ssh/ssh_host_*

# The gitolite user. Its home lives on the /data volume. (The gitolite3 RPM
# also creates a 'gitolite3' system user; it is unused.) The password field
# is set to '*' (not '!!') so sshd does not treat the account as locked.
RUN groupadd -g 1000 git \
 && useradd -u 1000 -g git -d /data/git -M -s /bin/sh git \
 && usermod -p '*' git

COPY gitolite/ /usr/local/share/coo-dataserver/
# ukm (admin key management over ssh) is upstream gitolite code from
# contrib/, which Fedora does not package. Pinned to the release Fedora
# ships (check with: rpm -q gitolite3).
ARG GITOLITE_VERSION=v3.6.15
ADD https://raw.githubusercontent.com/sitaramc/gitolite/${GITOLITE_VERSION}/contrib/commands/ukm \
    /usr/local/share/coo-dataserver/local/commands/ukm
# htpasswd: gitolite's own command (users set their web password over ssh),
# copied from the same release with one change: bcrypt (-B) instead of MD5
# (-m). Our copy in LOCAL_CODE takes precedence over Fedora's built-in. The
# build fails if upstream's line ever changes, so the patch can't silently
# not apply.
ADD https://raw.githubusercontent.com/sitaramc/gitolite/${GITOLITE_VERSION}/src/commands/htpasswd \
    /usr/local/share/coo-dataserver/local/commands/htpasswd
RUN f=/usr/local/share/coo-dataserver/local/commands/htpasswd \
 && grep -Eq "[\"']-mb[\"']" "$f" \
 && sed -Ei "s/([\"'])-mb([\"'])/\1-Bb\2/" "$f" \
 && grep -Eq "[\"']-Bb[\"']" "$f" \
 && sed -i '2i # coo-dataserver: copy of gitolite '"$GITOLITE_VERSION"' src/commands/htpasswd, -mb changed to -Bb (bcrypt)' "$f"
# git-annex-shell: gitolite's own wrapper, with one change: it names the repo
# folder in full (run1.git). Upstream passes 'run1', and once a dataset
# 'run1/calib' exists there is a plain folder of that name, which git-annex
# then opens instead of run1.git. Same check as above that the patch applied.
ADD https://raw.githubusercontent.com/sitaramc/gitolite/${GITOLITE_VERSION}/src/commands/git-annex-shell \
    /usr/local/share/coo-dataserver/local/commands/git-annex-shell
RUN f=/usr/local/share/coo-dataserver/local/commands/git-annex-shell \
 && grep -Fq '/$repo$end";' "$f" \
 && sed -i 's|/$repo$end";|/$repo.git$end";|' "$f" \
 && grep -Fq '/$repo.git$end";' "$f" \
 && sed -i '2i # coo-dataserver: copy of gitolite '"$GITOLITE_VERSION"' src/commands/git-annex-shell, with .git added to the repo path' "$f"
COPY server/annex-checkout server/annex-untrust-new server/annex-unsafe-links \
        /usr/local/bin/
COPY server/sshd_config /etc/ssh/sshd_config
COPY server/entrypoint.sh /usr/local/sbin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/annex-checkout /usr/local/bin/annex-untrust-new \
        /usr/local/bin/annex-unsafe-links \
        /usr/local/sbin/entrypoint.sh \
        /usr/local/share/coo-dataserver/local/commands/* \
        /usr/local/share/coo-dataserver/local/hooks/common/* \
        /usr/local/share/coo-dataserver/local/triggers/*

# /data/git   gitolite home (repositories, keys, logs)
# /data/www   one working-tree checkout per repo, served over HTTP
# /data/ssh   persistent sshd host keys
# /data/auth  htpasswd file for web access (read by the rclone container)
# They share one volume so checkouts can share annexed content (reflink or
# hard link)
# instead of copying it.
VOLUME ["/data"]
EXPOSE 22

# Release version, from the git tag (set by the release workflow; local
# builds pass `git describe` or leave it as "dev"). Last, so changing it
# doesn't invalidate the cached layers above.
ARG VERSION=dev
# This RUN is what makes a new version take effect: podman's build cache
# notices a changed build arg for RUN, but reuses old LABEL and ENV layers.
RUN echo "$VERSION" > /etc/coo-dataserver-version
LABEL org.opencontainers.image.version=$VERSION
ENV COO_DATASERVER_VERSION=$VERSION

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/sbin/entrypoint.sh"]
