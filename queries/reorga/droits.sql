-- Droits explicites des relations listées (aclexplode), à reporter sur les vues de transition.
-- Le bénéficiaire est déjà écrit comme un identifiant SQL (regrole le met entre guillemets si besoin).
-- Paramètres : deux tableaux de même longueur, schémas et relations.
SELECT n.nspname AS schema_,
       c.relname AS relation,
       CASE WHEN acl.grantee = 0 THEN 'PUBLIC' ELSE acl.grantee::regrole::text END AS beneficiaire,
       acl.privilege_type AS privilege,
       acl.is_grantable   AS transmissible
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN LATERAL aclexplode(c.relacl) AS acl (grantor, grantee, privilege_type, is_grantable)
WHERE (n.nspname, c.relname) IN (
    SELECT s, r FROM unnest(%(schemas)s::text[], %(relations)s::text[]) AS l (s, r)
)
ORDER BY 1, 2, 3, 4
