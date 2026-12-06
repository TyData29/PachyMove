-- Schémas existants : ceux de destination qui manquent sont à créer.
SELECT nspname AS schema_
FROM pg_namespace
ORDER BY 1
