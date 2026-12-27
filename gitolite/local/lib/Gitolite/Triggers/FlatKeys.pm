package Gitolite::Triggers::FlatKeys;

# gitolite INPUT trigger: keep key files flat (keydir/USER.pub or
# keydir/USER@LABEL.pub) when keys are managed over ssh with ukm or sskm.
#
# ukm and sskm commit to gitolite-admin with 'gitolite push', which skips
# access rules, so the VREF/NAME rule in gitolite.conf cannot stop them.
# This trigger checks their arguments before the command runs instead.
#
#   USER   lowercase letters, digits, '.' and '-', starting with a letter
#          or digit (ukm lowercases key names; gitolite's file-name check
#          rejects '_')
#   LABEL  lowercase letters, digits and '-' (a '.' would make gitolite
#          read the whole USER@LABEL as the user name)
#
# Also: a key that sskm added or deleted but that isn't confirmed yet logs in
# as 'zzz-marked-for-add-USER' (or -del-). gitolite would let that name read
# everything @all can read, so it may only run sskm, to confirm or undo.

use strict;
use warnings;

use Gitolite::Common;

my $USER  = qr/[a-z0-9][a-z0-9.-]*/;
my $LABEL = qr/[a-z0-9][a-z0-9-]*/;

sub input {
    my $cmd  = $ENV{SSH_ORIGINAL_COMMAND} // '';
    my $user = $ARGV[0] // '';      # gitolite sets GL_USER only later
    _die "this key isn't confirmed yet; it can only be used for 'sskm confirm-add \@LABEL'"
      if $user =~ /^zzz-marked/ and $cmd !~ /^sskm(?: |$)/;
    return if $cmd eq '';
    my ( $verb, $sub, $keyid ) = split ' ', $cmd;
    return unless defined $verb and defined $sub and defined $keyid;

    # 'ukm add KEYID': new key files only. Deleting is always allowed so a
    # badly named key can still be removed.
    if ( $verb eq 'ukm' and $sub eq 'add' ) {
        _die "ukm: key name '$keyid' is not allowed; 'zzz-marked' is used by sskm"
          if lc($keyid) =~ /^zzz-marked/;
        lc($keyid) =~ /^$USER(\@$LABEL)?$/
          or _die "ukm: key name '$keyid' is not allowed; use USER or USER\@LABEL\n"
          . "  (lowercase letters, digits, '-'; USER may also contain '.')";
    }

    # 'sskm add|del|confirm-add|... @LABEL'
    if ( $verb eq 'sskm' ) {
        $keyid =~ /^\@$LABEL$/
          or _die "sskm: key label '$keyid' is not allowed; use \@LABEL\n"
          . "  (lowercase letters, digits, '-')";
    }
    return;
}

1;
