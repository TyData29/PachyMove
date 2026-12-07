-- Bénéficiaires des privilèges par défaut sur les tables et vues (ALTER DEFAULT PRIVILEGES),
-- par schéma (NULL : tous les schémas). Une vue de transition les reçoit à sa création :
-- ils lui sont retirés avant d'y reporter les droits de la table.
SELECT DISTINCT
       n.nspname AS schema_,
       CASE WHEN acl.grantee = 0 THEN 'PUBLIC' ELSE acl.grantee::regrole::text END AS beneficiaire
FROM pg_default_acl d
LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
CROSS JOIN LATERAL aclexplode(d.defaclacl) AS acl (grantor, grantee, privilege_type, is_grantable)
WHERE d.defaclobjtype = 'r'
ORDER BY 1, 2
