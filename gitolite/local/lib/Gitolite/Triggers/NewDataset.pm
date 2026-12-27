package Gitolite::Triggers::NewDataset;

# gitolite PRE_CREATE trigger: which names a new dataset may have. Its web
# copy goes in WWW_ROOT/NAME, so the name must not put it among files that
# belong to somebody else:
#   - below an existing dataset (run1/calib): only for that dataset's owner;
#   - above existing datasets (run1, when there is a run1/calib): only if
#     they are all yours;
#   - below an HTTP-only folder: never.
# Runs before anything is created, for a push and for 'perms -c'. The worker
# (server/annex-checkout) checks folders again before it publishes.

use strict;
use warnings;

# No other perl modules: Fedora packages many of them (File::Find) separately,
# and gitolite can't even set itself up if a trigger doesn't load.
use Gitolite::Common;
use Gitolite::Triggers::HttpOnly;

# The gitolite user who created a dataset ("" if not recorded).
sub owner {
    my $repo = shift;
    open( my $fh, '<', "$repo/gl-creator" ) or return '';
    my $name = <$fh> // '';
    $name =~ s/\s+//g;
    return $name;
}

# The names in a folder. One that can't be read stops the creation.
sub entries {
    my $dir = shift;
    opendir( my $dh, $dir ) or _die "can't read '$dir': $!";
    return grep { $_ ne '.' and $_ ne '..' } readdir($dh);
}

# Does a folder hold files, not counting git checkouts inside it? (the same
# rule as has_loose_files in annex-checkout)
sub has_loose_files {
    my $top = shift;
    for my $path ( map { "$top/$_" } entries($top) ) {
        return 1 if -l $path or not -d $path;
        next if -e "$path/.git";
        return 1 if has_loose_files($path);
    }
    return 0;
}

# The datasets below a folder of REPO_BASE, as paths ending in .git.
sub datasets_below {
    my $top = shift;
    return map { /\.git$/ ? $_ : datasets_below($_) }
      grep { -d $_ and not -l $_ } map { "$top/$_" } entries($top);
}

sub pre_create {
    my ( undef, $repo, $user ) = @_;
    return unless defined $user;    # from gitolite.conf, so by an admin

    my %s = Gitolite::Triggers::HttpOnly::settings();
    my ( $base, $www ) = @s{qw(REPO_BASE WWW_ROOT)};
    _die "'$repo' can't be created: the server's settings are missing"
      unless $base and $www;

    my @parts = split m(/), $repo;
    pop @parts;
    my $path = '';
    while (@parts) {
        $path .= ( $path eq '' ? '' : '/' ) . shift @parts;
        if ( -d "$base/$path.git" ) {
            my $owner = owner("$base/$path.git");
            _die "'$repo' can't be created: '$path' is a dataset that belongs to '"
              . ( $owner || 'nobody' ) . "', and only its owner can add datasets below it"
              unless $owner eq $user;
            # The folder is this dataset's web copy: nothing more to check.
            last if -d "$www/$path/.git" and not -l "$www/$path";
        }
        my $dir = "$www/$path";
        _die "'$repo' can't be created: '$path' is a folder served over HTTPS only:\n"
          . '    ' . ( $s{WEB_URL} || '' ) . "/$path/"
          if -l $dir or -e "$dir/.git" or -d $dir && has_loose_files($dir);
    }

    return unless -d "$base/$repo";
    for my $dir ( datasets_below("$base/$repo") ) {
        next if owner($dir) eq $user;
        my $other = substr( $dir, length("$base/") );
        $other =~ s/\.git$//;
        _die "'$repo' can't be created: the dataset '$other' belongs to somebody else";
    }
    return;
}

1;
