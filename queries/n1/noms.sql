-- Noms déjà pris dans chaque schéma (tables, index, séquences, vues...), et index
-- GiST invalides avec leur table et leur première colonne : un index CONCURRENTLY
-- interrompu reste en place, invalide. Son nom n'est réutilisé que pour la même cible.
SELECT n.nspname::text AS schema_nom,
       c.relname::text AS nom,
       t.relname::text AS index_table,
       a.attname::text AS index_colonne
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_index x ON x.indexrelid = c.oid
    AND NOT x.indisvalid
    AND c.relam = (SELECT oid FROM pg_am WHERE amname = 'gist')
LEFT JOIN pg_class t ON t.oid = x.indrelid
LEFT JOIN pg_attribute a ON a.attrelid = x.indrelid AND a.attnum = x.indkey[0]
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
