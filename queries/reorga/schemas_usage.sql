-- Rôles qui ont l'usage de chaque schéma listé, appartenance aux groupes comprise : sans
-- lui, les droits sur une relation déplacée dans ce schéma ne servent plus.
-- Paramètre : tableau des schémas.
SELECT n.nspname              AS schema_,
       r.oid::regrole::text   AS role
FROM pg_namespace n
LEFT JOIN pg_roles r ON has_schema_privilege(r.oid, n.oid, 'USAGE')
WHERE n.nspname = ANY(%(schemas)s::text[])
ORDER BY 1, 2
