# One person's Nextcloud for leaving for good (apps/nextcloud/hooks.py): sh -s on stdin in the app
# container, then a step and the person's Nextcloud username. Their files are copied by the file
# mover, their calendars and contacts read and written over DAV with a short-lived app password.
#   exists <user>              exists=yes|no
#   token <user>               a new "Mu3Lab export" app password (the hooks delete it after use)
#   delete <user>              deletes the account and everything in it
#   scan <user>                makes Nextcloud see files copied into their folder
#   calendar <user> <uri>      makes the calendar unless it is there
#   addressbook <user> <uri>   makes the address book unless it is there
set -eu
occ() { runuser -u www-data -- php /var/www/html/occ "$@"; }
exists() { occ user:info "$1" >/dev/null 2>&1; }
case "$1" in
  exists)
    if exists "$2"; then echo "MU3LAB_OUTPUT exists=yes"; else echo "MU3LAB_OUTPUT exists=no"; fi ;;
  token)
    exists "$2" || { echo "MU3LAB_ERROR NOT_YET they haven't opened Nextcloud yet"; exit 3; }
    token=$(occ user:auth-tokens:add "$2" --name="Mu3Lab export" --no-interaction 2>&1 | tail -n 1 | tr -d '[:space:]')
    [ "${#token}" -ge 20 ] || { echo "MU3LAB_ERROR Nextcloud made no app password"; exit 3; }
    echo "MU3LAB_OUTPUT token=$token" ;;
  delete)
    exists "$2" || { echo "MU3LAB_OUTPUT none=yes"; exit 0; }
    occ user:delete "$2" >/dev/null
    echo "MU3LAB_OUTPUT deleted=yes" ;;
  scan)
    occ files:scan --path="$2/files" >/dev/null
    echo "MU3LAB_OUTPUT scanned=yes" ;;
  calendar)
    occ dav:create-calendar "$2" "$3" >/dev/null 2>&1 || true
    echo "MU3LAB_OUTPUT calendar=$3" ;;
  addressbook)
    occ dav:create-addressbook "$2" "$3" >/dev/null 2>&1 || true
    echo "MU3LAB_OUTPUT addressbook=$3" ;;
  *) echo "MU3LAB_ERROR unknown step"; exit 3 ;;
esac
