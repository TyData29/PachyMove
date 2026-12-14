from __future__ import annotations

import pytest

from pgaudit_runner.n1 import (
    Catalogue,
    ColonneGeom,
    Provenances,
    expr_corrigee,
    generer,
    lire_provenances,
    nom_index,
)


def catalogue() -> Catalogue:
    return Catalogue(
        colonnes=[
            ColonneGeom("eau_potable", "Canalisation", "geom", "MULTILINESTRING", cle=["gid"], types_cle=["integer"]),
            ColonneGeom("eau_potable", "zone_pression", "geom", "MULTIPOLYGON", index_spatial=True,
                        cle=["id", "secteur"], types_cle=["bigint", "character varying(5)"]),
            ColonneGeom("eau_potable", "sans_cle", "geom", "POLYGON"),
            ColonneGeom("TVB", "grain_bocager", "geom", "MULTIPOLYGON", cle=["id"], types_cle=["integer"]),
            ColonneGeom("urbanisme", "parcelles_bimby", "geom", "GEOMETRY", cle=["id"], types_cle=["integer"]),
            ColonneGeom("urbanisme", "plu", "geom", "MULTIPOLYGON", "p", cle=["id"], types_cle=["integer"]),
            ColonneGeom("urbanisme", "mv_synthese", "geom", "MULTIPOLYGON", "m", cle=[], types_cle=[]),
            ColonneGeom("reorga_cfg", "geometrie_anomalie", "geom_origine", "GEOMETRY", cle=["id"], types_cle=["bigint"]),
        ],
        noms={"eau_potable": {"Canalisation", "Canalisation_geom_gist"}},
        mots_cles={"user", "order"},
    )


PROVENANCES = Provenances(interne=["eau_potable", "urbanisme.parcelles_bimby", "urbanisme.plu"],
                          externe=["TVB", "urbanisme"])


def test_provenance_table_avant_schema():
    assert PROVENANCES.de("urbanisme", "parcelles_bimby") == "interne"
    assert PROVENANCES.de("urbanisme", "autre") == "externe"
    assert PROVENANCES.de("cadastre", "parcelle") == "a_classer"
    with pytest.raises(ValueError, match="interne et externe"):
        Provenances(interne=["eau*"], externe=["eau_potable"]).de("eau_potable", "x")


def test_lire_provenances(tmp_path):
    f = tmp_path / "p.yml"
    f.write_text("interne: [eau_potable, 'reseaux*']\nexterne: [TVB]\n", encoding="utf-8")
    p = lire_provenances(f)
    assert p.interne == ["eau_potable", "reseaux*"] and p.externe == ["TVB"]
    f.write_text("interne: [a]\nautre: [b]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="autre"):
        lire_provenances(f)
    f.write_text("interne: eau\n", encoding="utf-8")
    with pytest.raises(ValueError, match="liste"):
        lire_provenances(f)


def test_nom_index():
    pris = {"parcelle_geom_gist"}
    assert nom_index("parcelle", "geom", set(), {}) == "parcelle_geom_gist"
    assert nom_index("parcelle", "geom", pris, {}) == "parcelle_geom_gist_2"
    # Index invalide laisse par une creation interrompue : meme nom, supprime puis recree.
    assert nom_index("parcelle", "geom", pris, {"parcelle_geom_gist": ("parcelle", "geom")}) == "parcelle_geom_gist"
    # Index invalide sur une autre cible : son nom reste pris.
    assert nom_index("parcelle", "geom", pris, {"parcelle_geom_gist": ("parcelle", "geom_centre")}) \
        == "parcelle_geom_gist_2"
    long = nom_index("é" * 40, "geom", set(), {})
    assert len(long.encode("utf-8")) <= 63 and long.endswith("_gist")
    assert long != nom_index("é" * 41, "geom", set(), {})


def test_expression_de_correction_selon_le_type():
    assert expr_corrigee("g", "MULTIPOLYGON") == "st_multi(st_collectionextract(st_makevalid(g), 3))"
    assert expr_corrigee("g", "LINESTRING") == "st_collectionextract(st_makevalid(g), 2)"
    assert expr_corrigee("g", "MULTIPOLYGONM") == "st_multi(st_collectionextract(st_makevalid(g), 3))"
    assert expr_corrigee("g", "GEOMETRY") == "st_makevalid(g)"


def test_index_spatiaux():
    s = generer(catalogue(), PROVENANCES)
    i = s.index_spatiaux
    assert 'create index concurrently if not exists "Canalisation_geom_gist_2" on eau_potable."Canalisation" using gist (geom);' in i
    assert "zone_pression" not in i  # deja indexee
    assert "geometrie_anomalie" not in i  # schema de la table d'anomalies
    # Table partitionnee : pas de CONCURRENTLY possible, en commentaire et signalee
    assert "-- create index if not exists plu_geom_gist on urbanisme.plu using gist (geom);" in i
    assert any("urbanisme.plu.geom : table partitionnee" in a for a in s.avertissements)
    assert 'drop index concurrently if exists eau_potable."Canalisation_geom_gist_2";' in s.index_annuler
    assert s.nb_index == 5  # Canalisation, sans_cle, TVB, bimby, mv_synthese (plu a part)
    assert "set lock_timeout = '5s';" in i


def test_index_invalide_supprime_puis_recree():
    cat = catalogue()
    cat.noms["TVB"] = {"grain_bocager_geom_gist"}
    cat.index_invalides = {("TVB", "grain_bocager_geom_gist"): ("grain_bocager", "geom")}
    i = generer(cat, PROVENANCES).index_spatiaux
    assert i.index('drop index concurrently if exists "TVB".grain_bocager_geom_gist;') \
        < i.index('create index concurrently if not exists grain_bocager_geom_gist on "TVB".grain_bocager')


def test_index_invalide_d_une_autre_table_garde():
    cat = catalogue()
    cat.noms["TVB"] = {"grain_bocager_geom_gist"}
    cat.index_invalides = {("TVB", "grain_bocager_geom_gist"): ("haie", "geom")}
    i = generer(cat, PROVENANCES).index_spatiaux
    assert "drop index" not in i
    assert 'create index concurrently if not exists grain_bocager_geom_gist_2 on "TVB".grain_bocager' in i


def test_detection():
    d = generer(catalogue(), PROVENANCES, "reorga_cfg").detecter
    assert "create table if not exists reorga_cfg.geometrie_anomalie" in d
    assert "-- eau_potable.zone_pression.geom (interne)" in d
    assert "jsonb_build_object('id', t.id, 'secteur', t.secteur) as cle" in d
    assert "-- TVB.grain_bocager.geom (externe)" in d
    # Table sans cle : notee par ctid, jamais corrigeable
    bloc = d[d.index("-- eau_potable.sans_cle.geom"):]
    assert "jsonb_build_object('ctid', t.ctid::text)" in bloc and "coalesce(false, false)" in bloc
    assert "st_collectionextract(st_makevalid(t.geom), 3) as geom_corrigee" in bloc
    # Type de la colonne controle, sauf geometrie generique
    assert "geometrytype(i.geom_corrigee) = 'MULTILINESTRING'" in d
    bimby = d[d.index("-- urbanisme.parcelles_bimby.geom"):d.index("-- urbanisme.plu.geom")]
    assert "geometrytype" not in bimby and "st_makevalid(t.geom) as geom_corrigee" in bimby
    assert "-- reorga_cfg." not in d
    assert "on conflict (schema_nom, table_nom, colonne, cle) where etat = 'detectee' do update" in d
    # Un refus manuel survit a la detection suivante, sauf si la geometrie d'origine a change.
    assert "refusee = a.refusee and st_asewkb(a.geom_origine) = st_asewkb(excluded.geom_origine)" in d
    assert "refusee boolean not null default false" in d
    assert d.index("set lock_timeout = '5s';") < d.index("create schema if not exists")


def test_correction_interne_seulement():
    s = generer(catalogue(), PROVENANCES)
    c = s.corriger
    assert "update eau_potable.\"Canalisation\" t set geom = a.geom_corrigee" in c
    assert "t.id = (a.cle ->> 'id')::bigint and t.secteur = (a.cle ->> 'secteur')::character varying(5)" in c
    assert "st_asewkb(t.geom) = st_asewkb(a.geom_origine)" in c
    assert "a.provenance = 'interne'" in c
    assert "a.corrigeable and not a.refusee" in c
    assert '"TVB"' not in c  # externe
    assert "sans_cle" not in c  # pas de cle
    assert "mv_synthese" not in c  # vue materialisee
    assert "urbanisme.plu" in c  # partitionnee : la mise a jour passe par la table mere
    assert s.nb_internes == 4  # Canalisation, zone_pression, bimby, plu
    assert any("eau_potable.sans_cle.geom : table interne sans cle primaire" in a for a in s.avertissements)
    assert not any("TVB" in a for a in s.avertissements)


def test_annulation_toutes_provenances():
    a = generer(catalogue(), PROVENANCES).annuler
    assert "update \"TVB\".grain_bocager t set geom = a.geom_origine" in a
    assert "st_asewkb(t.geom) = st_asewkb(a.geom_corrigee)" in a
    assert "set etat = 'annulee'" in a


def test_une_transaction_par_table():
    cat = catalogue()
    cat.colonnes.append(ColonneGeom("eau_potable", "Canalisation", "geom_trace", "MULTILINESTRING",
                                    cle=["gid"], types_cle=["integer"]))
    s = generer(cat, PROVENANCES)
    for script in (s.corriger, s.annuler):
        bloc = script[script.index("-- eau_potable.Canalisation.geom\n"):]
        bloc = bloc[:bloc.index("commit;")]
        # Les deux colonnes dans la meme transaction, une instruction chacune
        assert "set geom = " in bloc and "set geom_trace = " in bloc
        assert "begin;" not in bloc
    assert s.corriger.count("begin;") == 4  # Canalisation, zone_pression, bimby, plu


def test_perimetre():
    s = generer(catalogue(), PROVENANCES, inclure=["eau_potable", "urbanisme.plu"], exclure=["eau_potable.sans_cle"])
    assert s.nb_colonnes == 3
    assert "TVB" not in s.detecter and "sans_cle" not in s.detecter


def test_sans_provenance_rien_a_corriger():
    s = generer(catalogue(), Provenances())
    assert s.nb_internes == 0 and "update eau_potable" not in s.corriger
    assert "(a_classer)" in s.detecter


def test_erreurs():
    assert generer(catalogue(), PROVENANCES, lock_timeout="5 secondes").erreurs
    conflit = Provenances(interne=["TVB"], externe=["TVB"])
    assert "interne et externe" in generer(catalogue(), conflit).erreurs[0]
