-- One person's LobeHub for leaving for good (apps/lobehub/hooks.py), run by psql in the postgres
-- container. Every column that points at users(id) is found from the database itself, so tables
-- LobeHub adds later are covered too. Functions are temporary (pg_temp): nothing stays behind.

-- Their rows, as {"table": {"columns": [...], "rows": [...]}}.
CREATE FUNCTION pg_temp.mu3lab_export(uid text) RETURNS json LANGUAGE plpgsql AS $fn$
DECLARE
  item record;
  found json;
  result jsonb := '{}'::jsonb;
BEGIN
  FOR item IN
    SELECT kcu.table_name AS tbl, array_agg(kcu.column_name::text) AS cols
    FROM information_schema.referential_constraints rc
    JOIN information_schema.key_column_usage kcu ON kcu.constraint_name = rc.constraint_name AND kcu.table_schema = rc.constraint_schema
    JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name = rc.unique_constraint_name AND ccu.table_schema = rc.unique_constraint_schema
    WHERE ccu.table_name = 'users' AND ccu.column_name = 'id' AND kcu.table_schema = 'public'
    GROUP BY kcu.table_name
  LOOP
    EXECUTE format(
      'SELECT coalesce(json_agg(t), ''[]''::json) FROM %I t WHERE %s', item.tbl,
      (SELECT string_agg(format('%I = $1', col), ' OR ') FROM unnest(item.cols) col)
    ) INTO found USING uid;
    IF json_array_length(found) > 0 THEN
      result := result || jsonb_build_object(item.tbl, jsonb_build_object('columns', to_jsonb(item.cols), 'rows', found::jsonb));
    END IF;
  END LOOP;
  RETURN result::json;
END
$fn$;

-- Put rows back (their user ids already changed to the new account's by the hooks); a row that is
-- there already stays. Checks between tables wait until all are in.
CREATE FUNCTION pg_temp.mu3lab_restore(data json) RETURNS integer LANGUAGE plpgsql AS $fn$
DECLARE
  item record;
  added integer;
  total integer := 0;
BEGIN
  SET LOCAL session_replication_role = replica;
  FOR item IN SELECT key AS tbl, value AS body FROM json_each(data) LOOP
    EXECUTE format(
      'INSERT INTO %I SELECT * FROM json_populate_recordset(null::%I, $1) ON CONFLICT DO NOTHING', item.tbl, item.tbl
    ) USING item.body -> 'rows';
    GET DIAGNOSTICS added = ROW_COUNT;
    total := total + added;
  END LOOP;
  RETURN total;
END
$fn$;
