from __future__ import annotations

import pytest

from pgaudit_runner.reorga_proposition import (
    RegleTable, RelationSource, Source, lire_regles, nom_schema, normaliser, proposer, remarques_nom, script,
)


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
    assert "date ou version dans le nom" in remarques_nom("pcrs_2025_t1")
    assert remarques_nom("grille_2000eme") == []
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


# --------------------------------------------------------------------------
# Règles de nommage
# --------------------------------------------------------------------------

REGLES = """
forme_schema: "{forme}"
lot: referentiels
schemas:
  bd_carthage: {{theme: hydro, etape: ref}}
  Référentiel:
    theme: limites_administratives
    etape: ref
    tables:
      - {{motif: "Voie*", theme: voirie}}
      - {{motif: "Zones urbanisées", theme: sol_occupation, nom: zone_urbanisee}}
      - {{motif: "Trait*", remplacee_par: bd_carthage.COURS_D_EAU}}
      - {{motif: "Absente*", theme: autre}}
"""


def regles(tmp_path, forme="{theme}_{etape}"):
    chemin = tmp_path / "regles.yml"
    chemin.write_text(REGLES.format(forme=forme), encoding="utf-8")
    return lire_regles(chemin)


def base_regles() -> dict:
    rels = base()
    for nom in ("Voies", "Zones urbanisées", "Trait de cote"):
        rels[("Référentiel", nom)] = RelationSource("Référentiel", nom, "r", ["id", "geom"])
    return rels


def test_nom_schema():
    assert nom_schema("{theme}_{etape}", "bd_topo", "ref") == "bd_topo_ref"
    assert nom_schema("{etape}_{theme}", "bd_topo", "ref") == "ref_bd_topo"
    assert nom_schema("{etape}_{theme}", "dechets", None) == "dechets"


def test_lire_regles(tmp_path):
    sources, lot = regles(tmp_path)
    assert lot == "referentiels"
    hydro, ref = sources
    assert (hydro.schema, hydro.arrivee, hydro.tables) == ("bd_carthage", "hydro_ref", [])
    assert ref.arrivee == "limites_administratives_ref"
    assert ref.tables[0] == RegleTable("Voie*", arrivee="voirie_ref")
    assert ref.tables[1] == RegleTable("Zones urbanisées", arrivee="sol_occupation_ref", nom="zone_urbanisee")
    assert ref.tables[2] == RegleTable("Trait*", remplacee_par=("bd_carthage", "COURS_D_EAU"))


def test_lire_regles_en_prefixe(tmp_path):
    hydro, ref = regles(tmp_path, "{etape}_{theme}")[0]
    assert (hydro.arrivee, ref.arrivee, ref.tables[0].arrivee) == ("ref_hydro", "ref_limites_administratives", "ref_voirie")


@pytest.mark.parametrize("contenu, message", [
    ("forme_schema: '{etape}'\nschemas: {a: {}}", "doit contenir {theme}"),
    ("forme_schema: '{theme}_{x}'\nschemas: {a: {}}", "seuls {theme} et {etape}"),
    ("schemas: {}", "au moins un schema"),
    ("schemas: {a: {tables: [{theme: x}]}}", "motif attendu"),
    ("schemas: {a: {tables: [{motif: t, remplacee_par: sans_point}]}}", "attendu schema.nom"),
    ("schemas: {a: {tables: [{motif: t, remplacee_par: s.t, theme: x}]}}", "ne se combine pas"),
])
def test_lire_regles_erreurs(tmp_path, contenu, message):
    chemin = tmp_path / "regles.yml"
    chemin.write_text(contenu, encoding="utf-8")
    with pytest.raises(ValueError, match=message.replace("{", r"\{").replace("}", r"\}")):
        lire_regles(chemin)


def test_proposition_avec_regles(tmp_path):
    sources, lot = regles(tmp_path)
    p = proposer(sources, base_regles(), set(), set(), lot)
    assert p.erreurs == []
    par_nom = {r.nom: r for r in p.relations}
    assert (par_nom["Commune"].nouveau_schema, par_nom["Commune"].nouvelle_table) == \
        ("limites_administratives_ref", "commune")
    assert (par_nom["Voies"].nouveau_schema, par_nom["Voies"].lot) == ("voirie_ref", "referentiels")
    assert (par_nom["Zones urbanisées"].nouveau_schema, par_nom["Zones urbanisées"].nouvelle_table) == \
        ("sol_occupation_ref", "zone_urbanisee")
    trait = par_nom["Trait de cote"]
    # Reste en place, ses couches vont vers la destination de bd_carthage.COURS_D_EAU.
    assert (trait.nouveau_schema, trait.nouvelle_table) == ("Référentiel", "Trait de cote")
    assert trait.cible == ("hydro_ref", "cours_d_eau")
    assert trait.colonnes == []
    assert p.inutilisees == ["Référentiel : aucune table ne correspond au motif Absente*"]


def test_remplacee_par_une_relation_deja_dans_la_correspondance():
    src = Source("Référentiel", "ref", [RegleTable("Trait*", remplacee_par=("bd_carthage", "COURS_D_EAU"))])
    p = proposer([src], base_regles(), {("bd_carthage", "COURS_D_EAU"): ("hydro_ref", "cours_eau")}, set())
    assert {r.nom: r.cible for r in p.relations}["Trait de cote"] == ("hydro_ref", "cours_eau")


def test_remplacee_par_une_relation_qui_ne_bouge_pas_ou_absente():
    src = Source("Référentiel", "ref", [RegleTable("Trait*", remplacee_par=("ref_hydro", "cours_d_eau"))])
    p = proposer([src], base_regles(), set(), set())
    assert {r.nom: r.cible for r in p.relations}["Trait de cote"] == ("ref_hydro", "cours_d_eau")
    src.tables[0].remplacee_par = ("ref_hydro", "absente")
    p = proposer([src], base_regles(), set(), set())
    assert p.erreurs == ["Référentiel.Trait de cote : remplacee par ref_hydro.absente, introuvable dans la base"]


def test_nom_impose_hors_charte():
    src = Source("Référentiel", "ref", [RegleTable("Voies", nom="Voies")])
    p = proposer([src], base_regles(), set(), set())
    assert p.erreurs == ["Référentiel.Voies : nom Voies hors charte (attendu : voies)"]


def test_script_avec_cible(tmp_path):
    sources, lot = regles(tmp_path)
    sql = script(proposer(sources, base_regles(), set(), set(), lot), "reorga_utils", set())
    assert ("insert into reorga_utils.cible (relation_id, nouveau_schema, nouvelle_table)\n"
            "select r.id, 'hydro_ref', 'cours_d_eau' from r;") in sql
