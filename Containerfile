# COO data server: gitolite + git-annex, with an HTTP-servable checkout of
# every repo. Build from the repo root: podman build -t coo-dataserver .
ARG FEDORA_VERSION=45
FROM registry.fedoraproject.org/fedora-minimal:${FEDORA_VERSION}

# fedora-minimal ships dnf5 on current releases and microdnf on older ones.
RUN pm=$(command -v dnf5 || command -v dnf || command -v microdnf) \
 && "$pm" -y install --setopt=install_weak_deps=0 \
        git-core git-annex gitolite3 openssh-server rsync tini \
        util-linux shadow-utils findutils hostname httpd-tools curl \
 && "$pm" clean all \
 && rm -f /etc/ssh/ssh_host_*

# The gitolite user. Its home lives on the /data volume. (The gitolite3 RPM
# also creates a 'gitolite3' system user; it is unused.) The password field
# is set to '*' (not '!!') so sshd does not treat the account as locked.
RUN groupadd -g 1000 git \
 && useradd -u 1000 -g git -d /data/git -M -s /bin/sh git \
 && usermod -p '*' git

# ukm (admin key management over ssh) is gitolite code from contrib/, which
# Fedora does not package. Pinned to the release Fedora ships (check with:
# rpm -q gitolite3); a new version needs a new checksum.
ARG GITOLITE_VERSION=v3.6.15
ARG UKM_SHA256=7957e8e237fc5e69d78b3b4762a94031b456163830b9de0b359ba867f23bb751
RUN d=/usr/local/share/coo-dataserver/local/commands \
 && mkdir -p "$d" \
 && curl -fsSL --retry 6 --retry-all-errors --max-time 30 -o "$d/ukm" \
        "https://raw.githubusercontent.com/sitaramc/gitolite/$GITOLITE_VERSION/contrib/commands/ukm" \
 && echo "$UKM_SHA256  $d/ukm" | sha256sum -c -

COPY gitolite/ /usr/local/share/coo-dataserver/
# Our versions of two of gitolite's own commands: Fedora's files plus
# gitolite/patches/. LOCAL_CODE takes precedence over the originals. The
# build fails if a patch doesn't apply exactly.
RUN cd /usr/local/share/coo-dataserver/local \
 && cp /usr/share/gitolite3/commands/htpasswd \
       /usr/share/gitolite3/commands/git-annex-shell commands/ \
 && git apply --verbose ../patches/*.patch
COPY server/annex-checkout server/annex-untrust-new server/annex-unsafe-links \
        server/adopt-dataset /usr/local/bin/
COPY server/sshd_config /etc/ssh/sshd_config
COPY server/entrypoint.sh /usr/local/sbin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/annex-checkout /usr/local/bin/annex-untrust-new \
        /usr/local/bin/annex-unsafe-links /usr/local/bin/adopt-dataset \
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
