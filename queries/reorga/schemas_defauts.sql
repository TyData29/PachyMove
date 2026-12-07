-- Privilèges par défaut propres aux schémas listés (ALTER DEFAULT PRIVILEGES FOR ROLE ...
-- IN SCHEMA ...), recopiés sur un schéma créé par la réorganisation : les tables créées
-- ensuite y reçoivent les mêmes droits. Les droits du rôle sur ses propres objets ne sont
-- pas repris. Paramètre : tableau des schémas.
SELECT n.nspname                   AS schema_,
       d.defaclrole::regrole::text AS role,
       d.defaclobjtype::text       AS type_objet,
       CASE WHEN acl.grantee = 0 THEN 'PUBLIC' ELSE acl.grantee::regrole::text END AS beneficiaire,
       acl.privilege_type          AS privilege,
       acl.is_grantable            AS transmissible
FROM pg_default_acl d
JOIN pg_namespace n ON n.oid = d.defaclnamespace
CROSS JOIN LATERAL aclexplode(d.defaclacl) AS acl (grantor, grantee, privilege_type, is_grantable)
WHERE n.nspname = ANY(%(schemas)s::text[])
  AND d.defaclobjtype IN ('r', 'S', 'f', 'T')
  AND acl.grantee <> d.defaclrole
ORDER BY 1, 2, 3, 4, 5
