from __future__ import annotations

from pgaudit_runner.reorga_proposition import RelationSource, normaliser, proposer, remarques_nom, script


def base() -> dict:
    rels = [
        RelationSource("bd_carthage", "COURS_D_EAU", "r", ["gid", "TOPONYME", "Classe", "geom"]),
        RelationSource("bd_carthage", "Plans d'eau 2019", "r", ["id", "Nom", "nom", "geom"]),
        RelationSource("bd_carthage", "v_cours_eau", "v", ["gid", "toponyme"]),
        RelationSource("bd_carthage", "mesures", "p", ["id"]),
        RelationSource("bd_carthage", "mesures_2024", "r", ["id"], partition=True),
        RelationSource("ref_hydro", "cours_d_eau", "r", ["id"]),
        RelationSource("Référentiel", "Commune", "r", ["id", "NOM"]),
    ]
    return {(r.schema, r.nom): r for r in rels}


def test_normaliser():
    assert normaliser("Plans d'eau 2019") == "plans_d_eau_2019"
    assert normaliser("Référentiel") == "referentiel"
    assert normaliser("  Œuvre--Écrite__ ") == "oeuvre_ecrite"
    assert normaliser("___") == "sans_nom"


def test_remarques_nom():
    assert remarques_nom("cours_eau") == []
    assert "date ou version dans le nom" in remarques_nom("plu_2019")
    assert "date ou version dans le nom" in remarques_nom("zonage_v2")
    assert any("nom de travail" in r for r in remarques_nom("parcelle_old"))
    assert any("nom de travail" in r for r in remarques_nom("hab_a_suppr"))
    assert "commence par un chiffre" in remarques_nom("3d_batiment")
    assert any("caracteres" in r for r in remarques_nom("x" * 31))


def test_proposition():
    p = proposer([("bd_carthage", "ref_hydro")], base(), set(), set())
    par_nom = {r.nom: r for r in p.relations}
    assert p.erreurs == []
    assert set(par_nom) == {"COURS_D_EAU", "Plans d'eau 2019", "v_cours_eau", "mesures"}
    assert p.ignorees == ["bd_carthage.mesures_2024 : partition, a ajouter a la main si elle change de schema"]

    cours = par_nom["COURS_D_EAU"]
    assert (cours.lot, cours.nouveau_schema, cours.nouvelle_table) == ("ref_hydro", "ref_hydro", "cours_d_eau_2")
    assert "ref_hydro.cours_d_eau deja pris" in cours.remarques
    assert cours.colonnes == [("TOPONYME", "toponyme"), ("Classe", "classe")]

    plans = par_nom["Plans d'eau 2019"]
    assert plans.nouvelle_table == "plans_d_eau_2019"
    assert plans.colonnes == []  # Nom et nom : doublon, rien n'est renommé
    assert any("colonnes en double" in r for r in plans.remarques)
    assert "date ou version dans le nom" in plans.remarques

    assert "vue" in par_nom["v_cours_eau"].remarques


def test_arrivee_par_defaut_et_lot():
    p = proposer([("Référentiel", None)], base(), set(), set(), lot="pilote")
    (r,) = p.relations
    assert (r.lot, r.nouveau_schema, r.nouvelle_table) == ("pilote", "referentiel", "commune")
    assert r.colonnes == [("NOM", "nom")]


def test_deja_dans_la_correspondance():
    p = proposer([("bd_carthage", "ref_hydro")], base(),
                 existantes={("bd_carthage", "v_cours_eau")},
                 destinations={("ref_hydro", "cours_d_eau_2")})
    par_nom = {r.nom: r for r in p.relations}
    assert p.deja == ["bd_carthage.v_cours_eau"]
    # cours_d_eau et cours_d_eau_2 sont pris : le suivant est proposé
    assert par_nom["COURS_D_EAU"].nouvelle_table == "cours_d_eau_3"


def test_deux_tables_vers_le_meme_nom():
    rels = base()
    rels[("hydro", "Cours d'eau")] = RelationSource("hydro", "Cours d'eau", "r", ["id"])
    rels[("hydro", "COURS_D_EAU")] = RelationSource("hydro", "COURS_D_EAU", "r", ["id"])
    p = proposer([("hydro", "eau")], rels, set(), set())
    assert sorted(r.nouvelle_table for r in p.relations) == ["cours_d_eau", "cours_d_eau_2"]


def test_deja_en_place():
    p = proposer([("ref_hydro", None)], base(), set(), set())
    (r,) = p.relations
    assert (r.nouveau_schema, r.nouvelle_table, r.remarques) == ("ref_hydro", "cours_d_eau", [])


def test_erreurs():
    p = proposer([("absent", None), ("bd_carthage", "Ref Hydro"), ("ref_hydro", None), ("ref_hydro", "x")],
                 base(), set(), set())
    assert p.erreurs == [
        "schema absent introuvable (ou vide)",
        "schema d'arrivee Ref Hydro hors charte (attendu : ref_hydro)",
        "schema ref_hydro demande deux fois",
    ]


def test_script():
    p = proposer([("bd_carthage", "ref_hydro")], base(), {("bd_carthage", "v_cours_eau")}, set())
    sql = script(p, "reorga_cfg", {"user"}, "Entete")
    assert sql.startswith("-- Entete\n")
    assert "--   - bd_carthage.v_cours_eau" in sql
    assert "begin;" in sql and sql.rstrip().endswith("commit;")
    assert ("values ('ref_hydro', 'bd_carthage', 'Plans d''eau 2019', 'ref_hydro', 'plans_d_eau_2019', "
            "'date ou version dans le nom; colonnes en double apres normalisation, non renommees : nom')") in sql
    assert "on conflict (ancien_schema, ancienne_table) do nothing\nreturning id" in sql
    assert "(values ('TOPONYME', 'toponyme'),\n        ('Classe', 'classe'))" in sql
    assert "insert into reorga_cfg.relation" in sql
    assert '"Mon schema".relation' in script(p, "Mon schema", set())
