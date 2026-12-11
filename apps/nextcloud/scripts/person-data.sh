# One person's whole Nextcloud (files, calendars, contacts, profile) for leaving for good
# (apps/nextcloud/hooks.py), with Nextcloud's own user migration: sh -s on stdin in the app
# container, then "export <user>", "import <user> <zip name>", "delete <user>" or "clean <zip name>".
# Zips pass through data/.mu3lab-exports, which the hooks copy to and from the person's export.
set -eu
dir=/var/www/html/data/.mu3lab-exports
occ() { runuser -u www-data -- php /var/www/html/occ "$@"; }
exists() { occ user:info "$1" >/dev/null 2>&1; }
case "$1" in
  export)
    exists "$2" || { echo "MU3LAB_OUTPUT none=yes"; exit 0; }
    occ app:enable user_migration >/dev/null
    mkdir -p "$dir/$2"
    chown www-data:www-data "$dir" "$dir/$2"
    find "$dir/$2" -mindepth 1 -delete
    occ user:export "$2" "$dir/$2"
    name=$(cd "$dir/$2" && ls -t -- *.zip | head -n 1)
    [ -n "$name" ] || { echo "MU3LAB_ERROR Nextcloud made no export"; exit 3; }
    echo "MU3LAB_OUTPUT zip=$2/$name" ;;
  import)
    exists "$2" || { echo "MU3LAB_ERROR NOT_YET they haven't opened Nextcloud yet"; exit 3; }
    case "$3" in */*|.*) echo "MU3LAB_ERROR unexpected file"; exit 3 ;; esac
    occ app:enable user_migration >/dev/null
    occ user:import --as "$2" "$dir/$3"
    rm -f -- "$dir/$3"
    echo "MU3LAB_OUTPUT imported=yes" ;;
  delete)
    exists "$2" || { echo "MU3LAB_OUTPUT none=yes"; exit 0; }
    occ user:delete "$2"
    echo "MU3LAB_OUTPUT deleted=yes" ;;
  clean)
    case "$2" in ..*|*/..*) exit 3 ;; esac
    rm -rf -- "${dir:?}/$2"
    echo "MU3LAB_OUTPUT cleaned=yes" ;;
  *) echo "MU3LAB_ERROR unknown step"; exit 3 ;;
esac
