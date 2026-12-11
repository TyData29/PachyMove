-- Relations de la base (tables, tables partitionnées, vues, vues matérialisées, tables
-- étrangères), hors schémas système. Sert à vérifier les noms de départ et d'arrivée.
SELECT n.nspname                          AS schema_,
       c.relname                          AS relation,
       c.relkind::text                    AS type_objet,
       c.relowner::regrole::text          AS proprietaire,
       obj_description(c.oid, 'pg_class') AS commentaire,
       c.relrowsecurity                   AS rls,
       c.relispartition                   AS partition,
       EXISTS (SELECT 1 FROM pg_constraint k
               WHERE k.conrelid = c.oid AND k.contype = 'p') AS cle_primaire
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg\_%'
ORDER BY 1, 2
