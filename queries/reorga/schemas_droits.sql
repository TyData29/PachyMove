-- Propriétaire et droits explicites des schémas listés (usage, création), recopiés sur un
-- schéma créé par la réorganisation. Une ligne sans bénéficiaire pour un schéma sans droit
-- explicite. Le bénéficiaire est déjà écrit comme un identifiant SQL.
-- Paramètre : tableau des schémas.
SELECT n.nspname                 AS schema_,
       n.nspowner::regrole::text AS proprietaire,
       CASE WHEN acl.grantee = 0 THEN 'PUBLIC' ELSE acl.grantee::regrole::text END AS beneficiaire,
       acl.privilege_type        AS privilege,
       acl.is_grantable          AS transmissible
FROM pg_namespace n
LEFT JOIN LATERAL aclexplode(n.nspacl) AS acl (grantor, grantee, privilege_type, is_grantable) ON true
WHERE n.nspname = ANY(%(schemas)s::text[])
ORDER BY 1, 3, 4
