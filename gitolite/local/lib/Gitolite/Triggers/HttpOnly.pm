package Gitolite::Triggers::HttpOnly;

# gitolite INPUT trigger: plain (non-git) folders in the web root are served
# over HTTPS only. If someone tries to clone, fetch, push to or use
# git-annex on such a name, stop with a message pointing at the web address
# instead of a confusing "repository not found" (or, for a push, quietly
# creating a dataset that would clash with the folder).
#
# A name is "HTTP only" when WWW_ROOT/NAME is a directory without a .git
# inside it and no dataset has that name. (A dataset that isn't shared on the
# web can have a plain folder of the same name; it must stay reachable.)

use strict;
use warnings;

use Gitolite::Common;

sub settings {
    my %s;
    my $f = $ENV{COO_DATASERVER_ENV} || '/etc/coo-dataserver.env';
    open( my $fh, '<', $f ) or return %s;
    while (<$fh>) {
        $s{$1} = $2 if /^([A-Z_]+)=(.*)$/;
    }
    return %s;
}

sub repo_of {
    my $cmd = shift;
    # git-upload-pack 'name', git-receive-pack '/name.git', ...
    return $1 if $cmd =~ m(^git-[a-z-]+ '/?([^']+?)(?:\.git)?/?'$);
    # git-annex-shell 'configlist' '/~/name' ...
    return $1 if $cmd =~ m(^git-annex-shell '\w+' '/(?:~/)?([^']+?)(?:\.git)?/?');
    return;
}

sub input {
    my $cmd  = $ENV{SSH_ORIGINAL_COMMAND} or return;
    my $repo = repo_of($cmd) or return;
    return if $repo =~ /\.\./;

    my %s   = settings();
    my $www = $s{WWW_ROOT} or return;
    my $dir = "$www/$repo";
    return unless -d $dir and not -e "$dir/.git";
    return if $s{REPO_BASE} and -d "$s{REPO_BASE}/$repo.git";

    my $url = ( $s{WEB_URL} || '' ) . "/$repo/";
    _die "'$repo' is served over HTTPS only (it is not a git-annex dataset):\n"
      . "    $url\n"
      . "Open it in a browser or as a WebDAV drive, with your web login.";
}

1;
