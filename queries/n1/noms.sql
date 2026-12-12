-- Noms déjà pris dans chaque schéma (tables, index, séquences, vues...), et index
-- invalides : un index CONCURRENTLY interrompu reste en place, invalide.
SELECT n.nspname::text AS schema_nom,
       c.relname::text AS nom,
       (c.relkind = 'i' AND NOT coalesce(x.indisvalid, true)) AS index_invalide
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_index x ON x.indexrelid = c.oid
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
