-- Colonnes des relations listées, dans l'ordre de la table.
-- defaut : valeur par défaut (hors colonne générée) ou identité BY DEFAULT, à reporter sur
-- la vue de transition. identite : a (ALWAYS), d (BY DEFAULT) ou vide. generee : colonne
-- générée (GENERATED ALWAYS AS).
-- Paramètres : deux tableaux de même longueur, schémas et relations.
SELECT n.nspname           AS schema_,
       c.relname           AS relation,
       a.attname           AS colonne,
       a.attacl IS NOT NULL AS droits_colonne,
       (a.atthasdef AND a.attgenerated = '') OR a.attidentity = 'd' AS defaut,
       a.attidentity::text AS identite,
       a.attgenerated <> '' AS generee
FROM pg_attribute a
JOIN pg_class c     ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE a.attnum > 0
  AND NOT a.attisdropped
  AND (n.nspname, c.relname) IN (
      SELECT s, r FROM unnest(%(schemas)s::text[], %(relations)s::text[]) AS l (s, r)
  )
ORDER BY n.nspname, c.relname, a.attnum
