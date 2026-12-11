# One person's short-lived Immich key for an import or an export (apps/immich/hooks.py), made and
# removed in the database container: sh -s on stdin, then "create <email>" or "remove <email>".
# "--admin" in place of the email is Immich's first administrator (deleting someone needs one).
set -eu
q() { psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At "$@"; }
[ -n "${2:-}" ] || { echo "MU3LAB_ERROR the person's email is missing"; exit 3; }
if [ "$2" = "--admin" ]; then
  user=$(q -c "select id from \"user\" where \"isAdmin\" and \"deletedAt\" is null and status='active' order by \"createdAt\" limit 1;")
else
  user=$(printf '%s\n' "select id from \"user\" where lower(email) = lower(:'email') and \"deletedAt\" is null and status='active';" \
    | q -v email="$2")
fi
if [ -z "$user" ]; then
  echo "MU3LAB_ERROR Open Immich and sign in once first, so your Immich account exists"
  exit 3
fi
case "$user" in *[!0-9a-f-]*) echo "MU3LAB_ERROR unexpected Immich user id"; exit 3 ;; esac
case "$1" in
  create)
    token=$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 43)
    digest=$(printf '%s' "$token" | sha256sum | cut -d' ' -f1)
    q -c "BEGIN;
DELETE FROM api_key WHERE \"userId\" = '$user'::uuid AND name = 'Mu3Lab import';
INSERT INTO api_key (id, name, key, \"userId\", permissions, \"createdAt\", \"updatedAt\", \"updateId\")
VALUES (gen_random_uuid(), 'Mu3Lab import', decode('$digest', 'hex'), '$user'::uuid, ARRAY['all']::varchar[], now(), now(), gen_random_uuid());
COMMIT;" >/dev/null
    echo "MU3LAB_OUTPUT api_key=$token" ;;
  remove)
    q -c "DELETE FROM api_key WHERE \"userId\" = '$user'::uuid AND name = 'Mu3Lab import';" >/dev/null
    echo "MU3LAB_OUTPUT removed=yes" ;;
  *) echo "MU3LAB_ERROR unknown step"; exit 3 ;;
esac
