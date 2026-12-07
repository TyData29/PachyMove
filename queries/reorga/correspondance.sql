-- Tables de correspondance (format : qgis-pgservice-toolkit, docs/format-correspondance.md).
-- {schema} est remplacé par le schéma des tables de correspondance (reorga_cfg par défaut).
-- Une ligne par relation, avec ses colonnes renommées valables pour toutes les cibles
-- (lignes sans profil) et ses cibles de profil, en JSON.
SELECT r.id,
       r.lot,
       r.ancien_schema,
       r.ancienne_table,
       r.nouveau_schema,
       r.nouvelle_table,
       r.action,
       r.etat,
       r.description,
       coalesce((
           SELECT json_agg(json_build_array(co.ancienne_colonne, co.nouvelle_colonne) ORDER BY co.id)
           FROM {schema}.colonne co
           WHERE co.relation_id = r.id AND co.profil_id IS NULL
       ), '[]'::json) AS colonnes,
       coalesce((
           SELECT json_agg(json_build_array(p.nom, ci.nouveau_schema, ci.nouvelle_table) ORDER BY ci.id)
           FROM {schema}.cible ci
           LEFT JOIN {schema}.profil p ON p.id = ci.profil_id
           WHERE ci.relation_id = r.id
       ), '[]'::json) AS cibles
FROM {schema}.relation r
ORDER BY r.id
