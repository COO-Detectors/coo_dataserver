# COO data server: gitolite + git-annex, with an HTTP-servable checkout of
# every repo. Build from the repo root: podman build -t coo-dataserver .
ARG FEDORA_VERSION=45
FROM registry.fedoraproject.org/fedora-minimal:${FEDORA_VERSION}

# fedora-minimal ships dnf5 on current releases and microdnf on older ones.
RUN pm=$(command -v dnf5 || command -v dnf || command -v microdnf) \
 && "$pm" -y install --setopt=install_weak_deps=0 \
        git-core git-annex gitolite3 openssh-server rsync tini \
        util-linux shadow-utils findutils \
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
COPY server/annex-checkout /usr/local/bin/annex-checkout
COPY server/sshd_config /etc/ssh/sshd_config
COPY server/entrypoint.sh /usr/local/sbin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/annex-checkout /usr/local/sbin/entrypoint.sh \
        /usr/local/share/coo-dataserver/local/commands/ukm \
        /usr/local/share/coo-dataserver/local/hooks/common/* \
        /usr/local/share/coo-dataserver/local/triggers/*

# /data/git   gitolite home (repositories, keys, logs)
# /data/www   one working-tree checkout per repo, served over HTTP
# /data/ssh   persistent sshd host keys
# They share one volume so checkouts can hard-link annexed content
# instead of copying it.
VOLUME ["/data"]
EXPOSE 22

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/sbin/entrypoint.sh"]
