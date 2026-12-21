# Supabase migrations

- One `.sql` file per change. Name it `YYYYMMDDHHMM_short_name.sql`.
- Migrations are applied only by the owner through the `Human-Gated Supabase
  Migration` workflow (protected `production` environment).
- `control/supabase_ops.py migrate` refuses files outside this folder and
  refuses destructive statements (DROP / TRUNCATE / DELETE) unless the
  `--allow-destructive` flag is passed by the owner after review.
- Roll back with `mode=rollback` and the timestamp version prefix.
