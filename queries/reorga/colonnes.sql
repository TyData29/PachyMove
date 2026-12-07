-- Colonnes des relations listées, dans l'ordre de la table.
-- Paramètres : deux tableaux de même longueur, schémas et relations.
SELECT n.nspname           AS schema_,
       c.relname           AS relation,
       a.attname           AS colonne,
       a.attacl IS NOT NULL AS droits_colonne
FROM pg_attribute a
JOIN pg_class c     ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE a.attnum > 0
  AND NOT a.attisdropped
  AND (n.nspname, c.relname) IN (
      SELECT s, r FROM unnest(%(schemas)s::text[], %(relations)s::text[]) AS l (s, r)
  )
ORDER BY n.nspname, c.relname, a.attnum
