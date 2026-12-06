-- Déclencheurs des relations listées : leurs fonctions citent souvent les colonnes par leur nom.
-- Paramètres : deux tableaux de même longueur, schémas et relations.
SELECT n.nspname                  AS schema_,
       c.relname                  AS relation,
       t.tgname                   AS declencheur,
       t.tgfoid::regprocedure::text AS fonction
FROM pg_trigger t
JOIN pg_class c     ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE NOT t.tgisinternal
  AND (n.nspname, c.relname) IN (
      SELECT s, r FROM unnest(%(schemas)s::text[], %(relations)s::text[]) AS l (s, r)
  )
ORDER BY 1, 2, 3
