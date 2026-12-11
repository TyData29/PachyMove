-- Colonnes géométriques des tables et vues matérialisées : type déclaré, index
-- spatial valide (géométrie en première colonne d'un index GiST ou SP-GiST),
-- colonnes de la clé primaire et leurs types.
SELECT gc.f_table_schema::text   AS schema_nom,
       gc.f_table_name::text     AS table_nom,
       gc.f_geometry_column::text AS colonne,
       upper(gc.type)::text      AS type_geom,
       c.relkind::text           AS type_objet,
       EXISTS (
           SELECT 1
           FROM pg_index x
           JOIN pg_class ic ON ic.oid = x.indexrelid
           JOIN pg_am am    ON am.oid = ic.relam
           WHERE x.indrelid = c.oid
             AND x.indisvalid
             AND x.indkey[0] = a.attnum
             AND am.amname IN ('gist', 'spgist')
       ) AS index_spatial,
       coalesce((
           SELECT array_agg(ka.attname::text ORDER BY k.ordre)
           FROM pg_index p
           CROSS JOIN LATERAL unnest(p.indkey::int2[]) WITH ORDINALITY AS k(attnum, ordre)
           JOIN pg_attribute ka ON ka.attrelid = c.oid AND ka.attnum = k.attnum
           WHERE p.indrelid = c.oid AND p.indisprimary
       ), '{}') AS cle,
       coalesce((
           SELECT array_agg(format_type(ka.atttypid, ka.atttypmod) ORDER BY k.ordre)
           FROM pg_index p
           CROSS JOIN LATERAL unnest(p.indkey::int2[]) WITH ORDINALITY AS k(attnum, ordre)
           JOIN pg_attribute ka ON ka.attrelid = c.oid AND ka.attnum = k.attnum
           WHERE p.indrelid = c.oid AND p.indisprimary
       ), '{}') AS types_cle
FROM geometry_columns gc
JOIN pg_namespace n ON n.nspname = gc.f_table_schema
JOIN pg_class c     ON c.relnamespace = n.oid AND c.relname = gc.f_table_name
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = gc.f_geometry_column AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p', 'm')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast', 'topology', 'tiger', 'tiger_data')
ORDER BY 1, 2, 3
