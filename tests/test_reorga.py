from __future__ import annotations

from pgaudit_runner.reorga import Catalogue, RelationCat, Renommage, SchemaCat, Sql, generer

MOTS_CLES = {"user", "order", "table"}


def catalogue(extra: dict | None = None) -> Catalogue:
    rels = {
        ("reseaux", "Canalisation AEP"): RelationCat(
            "reseaux", "Canalisation AEP", "r",
            colonnes=["gid", "Diametre", "Date pose", "commentaire_old", "the_geom"],
            proprietaire="sig_admin",
            droits=[("lecteurs", "SELECT", False), ('"Agents SIG"', "UPDATE", True),
                    ('"Agents SIG"', "INSERT", True), ("sig_admin", "SELECT", False)],
            declencheurs=[("maj_date", "reseaux.maj_date()")],
        ),
        ("reseaux", "Secteur"): RelationCat("reseaux", "Secteur", "v", colonnes=["id", "Nom secteur"]),
        ("test", "essai"): RelationCat("test", "essai", "r", colonnes=["id"]),
        ("ref", "commune"): RelationCat("ref", "commune", "r", colonnes=["id", "NOM", "order"]),
    }
    rels.update(extra or {})
    return Catalogue(rels, {"reseaux", "test", "ref", "public"}, MOTS_CLES, 160000)


def renommages() -> list[Renommage]:
    return [
        Renommage(1, "eau", "reseaux", "Canalisation AEP", "eau", "aep_canalisation", "repointer",
                  colonnes=[("gid", "id"), ("Diametre", "diametre_mm"), ("Date pose", "date_pose"),
                            ("the_geom", "geom"), ("commentaire_old", None)],
                  cibles=[("saisie_eau", "eau", "aep_canalisation"), (None, "eau", "v_aep_canalisation")]),
        Renommage(2, "eau", "reseaux", "Secteur", "eau", "aep_secteur", "repointer",
                  colonnes=[("Nom secteur", "nom")]),
        Renommage(3, "divers", "test", "essai", None, None, "signaler"),
        Renommage(4, "ref", "ref", "commune", "ref", "commune", "repointer",
                  colonnes=[("NOM", "nom"), ("order", "ordre")]),
    ]


def test_identifiants_comme_quote_ident():
    q = Sql(MOTS_CLES)
    assert q.ident("aep_canalisation") == "aep_canalisation"
    assert q.ident("Canalisation AEP") == '"Canalisation AEP"'
    assert q.ident("order") == '"order"'
    assert q.ident("2025_parcelle") == '"2025_parcelle"'
    assert q.ident('a"b') == '"a""b"'
    assert q.litteral("l'eau") == "'l''eau'"


def test_script_appliquer():
    s = generer(renommages(), catalogue())
    assert not s.erreurs
    a = s.appliquer
    assert "create schema if not exists eau;" in a
    # colonnes renommees avant le deplacement, sur l'ancien nom
    assert 'alter table reseaux."Canalisation AEP" rename column gid to id;' in a
    assert 'alter table reseaux."Canalisation AEP" rename column "Date pose" to date_pose;' in a
    assert 'alter table reseaux."Canalisation AEP" rename to aep_canalisation;' in a
    assert "alter table reseaux.aep_canalisation set schema eau;" in a
    assert a.index("rename column gid") < a.index("rename to aep_canalisation") < a.index("set schema eau")
    # vue de transition avec les anciens noms, dans l'ordre de la table
    assert ('create view reseaux."Canalisation AEP" with (security_invoker = true) as\nselect id as gid,\n       diametre_mm as "Diametre",\n'
            '       date_pose as "Date pose",\n       commentaire_old,\n       geom as the_geom\n'
            'from eau.aep_canalisation;') in a
    assert "comment on view reseaux.\"Canalisation AEP\" is 'Vue de transition vers eau.aep_canalisation" in a
    assert 'grant select on reseaux."Canalisation AEP" to lecteurs;' in a
    assert 'grant insert, update on reseaux."Canalisation AEP" to "Agents SIG" with grant option;' in a
    # meme proprietaire que la table, droits du proprietaire implicites
    assert 'alter view reseaux."Canalisation AEP" owner to sig_admin;' in a
    assert "to sig_admin;" not in a.replace("owner to sig_admin;", "")
    # une vue se renomme avec alter view
    assert 'alter view reseaux."Secteur" rename column "Nom secteur" to nom;' in a
    assert a.strip().startswith("--") and "begin;" in a and a.rstrip().endswith("commit;")


def test_renommage_sur_place_sans_vue():
    s = generer(renommages(), catalogue())
    a = s.appliquer
    assert "alter table ref.commune rename column \"NOM\" to nom;" in a
    assert 'alter table ref.commune rename column "order" to ordre;' in a
    assert "create view ref.commune" not in a
    assert any("renommees sur place" in w for w in s.avertissements)


def test_avertissements():
    s = generer(renommages(), catalogue())
    w = "\n".join(s.avertissements)
    assert "commentaire_old sans nouveau nom" in w
    assert "declencheur maj_date" in w
    assert "eau.v_aep_canalisation (cible par defaut) n'existe pas" in w
    assert "schema eau cree" in w
    assert "eau.aep_canalisation (profil" not in w  # la cible est la destination elle-meme
    assert "test.essai : action signaler sans destination" in s.appliquer
    assert "A relire avant de lancer" in s.appliquer


def test_cible_creee_par_le_meme_script():
    # Copie remplacee par une relation deplacee dans le meme passage : pas d'avertissement.
    r = renommages()
    r[3].cibles = [(None, "eau", "aep_secteur")]
    w = "\n".join(generer(r, catalogue()).avertissements)
    assert "eau.aep_secteur (cible par defaut) n'existe pas" not in w


def test_cible_creee_par_un_lot_non_choisi():
    # La destination d'un autre lot n'existera pas au repointage de ce lot : avertissement.
    r = renommages()
    r[3].cibles = [(None, "eau", "aep_secteur")]
    w = "\n".join(generer(r, catalogue(), lots=["ref"]).avertissements)
    assert "eau.aep_secteur (cible par defaut) n'existe pas" in w


def test_script_annuler_inverse():
    s = generer(renommages(), catalogue())
    u = s.annuler
    assert 'drop view if exists reseaux."Canalisation AEP";' in u
    assert "alter table eau.aep_canalisation set schema reseaux;" in u
    assert 'alter table reseaux.aep_canalisation rename to "Canalisation AEP";' in u
    assert 'alter table reseaux."Canalisation AEP" rename column id to gid;' in u
    assert u.index("select 'eau.aep_canalisation'::regclass;") \
        < u.index("drop view if exists reseaux.\"Canalisation AEP\"") \
        < u.index("alter table eau.aep_canalisation set schema reseaux;") \
        < u.index('rename to "Canalisation AEP"') < u.index("rename column id to gid")
    # relations dans l'ordre inverse
    assert u.index("ref.commune") < u.index("eau.aep_secteur") < u.index("eau.aep_canalisation")
    assert "--   drop schema eau;" in u


def test_fin_transition():
    f = generer(renommages(), catalogue()).fin_transition
    assert 'drop view if exists reseaux."Canalisation AEP";' in f
    assert 'drop view if exists reseaux."Secteur";' in f
    assert f.index("select 'eau.aep_secteur'::regclass;") < f.index('drop view if exists reseaux."Secteur";')
    assert "drop view if exists ref.commune" not in f
    assert "pg_stat_statements" in f


def test_lot():
    s = generer(renommages(), catalogue(), lots=["ref"])
    assert s.nb_relations == 1
    assert "aep_canalisation" not in s.appliquer
    assert generer(renommages(), catalogue(), lots=["inconnu"]).erreurs


def test_erreurs():
    r = renommages()
    r[0].colonnes.append(("inconnue", "x"))
    r[1].colonnes.append(("id", "nom"))
    s = generer(r, catalogue({("eau", "aep_secteur"): RelationCat("eau", "aep_secteur", "r")}))
    e = "\n".join(s.erreurs)
    assert "colonne inconnue introuvable" in e
    assert "eau.aep_secteur existe deja" in e
    assert not s.appliquer

    s = generer([Renommage(9, None, "x", "absente", "y", "z", "repointer")], catalogue())
    assert "x.absente : relation introuvable" in s.erreurs[0]


def test_doublon_et_enchainement():
    r = renommages()
    r.append(Renommage(5, "eau", "test", "essai", "eau", "aep_canalisation", "repointer"))
    r.append(Renommage(6, "eau", "eau", "aep_secteur", "eau", "secteur", "repointer"))
    e = "\n".join(generer(r, catalogue()).erreurs)
    assert "eau.aep_canalisation : destination de plusieurs relations" in e
    assert "enchainement" in e


def test_colonnes_en_double():
    r = renommages()
    r[3].colonnes.append(("id", "nom"))
    assert any("colonnes en double" in e for e in generer(r, catalogue()).erreurs)


def test_deja_applique():
    cat = catalogue({
        ("eau", "aep_canalisation"): RelationCat(
            "eau", "aep_canalisation", "r", colonnes=["id", "diametre_mm", "date_pose", "commentaire_old", "geom"]),
    })
    cat.relations[("reseaux", "Canalisation AEP")] = RelationCat(
        "reseaux", "Canalisation AEP", "v", commentaire="Vue de transition vers eau.aep_canalisation, a supprimer")
    s = generer(renommages(), cat)
    assert not s.erreurs
    assert "reseaux.Canalisation AEP -> eau.aep_canalisation : deja appliquee" in s.appliquer
    assert "rename column gid" not in s.appliquer
    assert "create view reseaux.\"Canalisation AEP\"" not in s.appliquer
    # mais reprise dans annuler et fin_transition, pour une generation relancee apres coup
    assert 'drop view if exists reseaux."Canalisation AEP";' in s.annuler
    assert 'alter table reseaux."Canalisation AEP" rename column id to gid;' in s.annuler
    assert 'drop view if exists reseaux."Canalisation AEP";' in s.fin_transition
    # colonnes deja renommees sur place : ignorees
    cat.relations[("ref", "commune")].colonnes = ["id", "nom", "ordre"]
    s = generer(renommages(), cat)
    assert "ref.commune rename column" not in s.appliquer


def test_vue_de_transition_mais_destination_incoherente():
    cat = catalogue({("eau", "aep_canalisation"): RelationCat("eau", "aep_canalisation", "r", colonnes=["id"])})
    cat.relations[("reseaux", "Canalisation AEP")] = RelationCat(
        "reseaux", "Canalisation AEP", "v", commentaire="Vue de transition vers eau.aep_canalisation, a supprimer")
    e = "\n".join(generer(renommages(), cat).erreurs)
    assert "vue de transition presente ; eau.aep_canalisation existe mais sans les colonnes diametre_mm" in e


def test_garde_avant_suppression_de_vue():
    s = generer(renommages(), catalogue())
    for script in (s.annuler, s.fin_transition):
        garde = script.index("do $garde$")
        assert "starts_with(coalesce(obj_description(to_regclass('reseaux.\"Canalisation AEP\"'), 'pg_class'), ''), " \
               "'Vue de transition vers eau.aep_canalisation,')" in script
        assert "raise exception '%', " in script
        assert garde < script.index('drop view if exists reseaux."Canalisation AEP";')
    # le delimiteur change si un nom le contient
    r = [Renommage(1, None, "test", "essai", "eau", "x$garde$y", "repointer")]
    f = generer(r, catalogue()).fin_transition
    assert "do $garde_$" in f and f.count("$garde_$") == 2


def test_litteral_avec_antislash():
    assert Sql.litteral("a\\b'c") == "E'a\\\\b''c'"
    assert Sql.litteral("abc") == "'abc'"


def test_saut_de_ligne_dans_un_nom_reste_en_commentaire():
    r = [Renommage(1, "l\not", "test", "essai", "eau", "essai\nselect 1;", "repointer")]
    s = generer(r, catalogue())
    assert "-- test.essai -> eau.essai select 1; (lot l ot)" in s.appliquer.splitlines()
    assert "-- eau.essai select 1; -> test.essai" in s.annuler.splitlines()
    assert not any(l.startswith("select 1; (lot") for l in s.appliquer.splitlines())
    assert "select 1; -> test.essai" not in s.annuler.splitlines()


def test_doublons_dans_la_correspondance():
    r = renommages()
    r.append(Renommage(7, "eau", "reseaux", "Secteur", "eau", "secteur_bis", "repointer"))
    assert any("reseaux.Secteur : plusieurs lignes pour la meme relation" in e for e in generer(r, catalogue()).erreurs)
    r = renommages()
    r[3].colonnes.append(("NOM", "libelle"))
    assert any("plusieurs lignes pour la colonne NOM" in e for e in generer(r, catalogue()).erreurs)


def test_nom_intermediaire_pris_par_un_plan_precedent():
    cat = catalogue({("s3", "c"): RelationCat("s3", "c", "r", colonnes=["id"]),
                     ("s1", "a"): RelationCat("s1", "a", "r", colonnes=["id"])})
    r = [Renommage(1, None, "s3", "c", "s1", "b", "signaler"),
         Renommage(2, None, "s1", "a", "s2", "b", "signaler")]
    s = generer(r, cat)
    assert not s.erreurs
    # s1.b est pris par le premier plan : le second deplace d'abord, renomme ensuite
    assert "alter table s1.a set schema s2;" in s.appliquer
    assert "alter table s2.a rename to b;" in s.appliquer
    assert "alter table s1.a rename to b;" not in s.appliquer


def test_origine_absente():
    # Vue de transition deja supprimee : la destination a les colonnes attendues, c'est applique.
    cat = catalogue({("eau", "aep_secteur"): RelationCat("eau", "aep_secteur", "v", colonnes=["id", "nom"])})
    del cat.relations[("reseaux", "Secteur")]
    s = generer(renommages()[1:2], cat)
    assert not s.erreurs
    assert 'alter view reseaux."Secteur" rename column nom to "Nom secteur";' in s.annuler
    assert "drop view" not in s.annuler
    # Destination sans les colonnes attendues : la source manque vraiment.
    cat.relations[("eau", "aep_secteur")].colonnes = ["id", "libelle"]
    assert "reseaux.Secteur : relation introuvable" in generer(renommages()[1:2], cat).erreurs[0]


def test_colonnes_en_chaine():
    r = renommages()
    r[3].colonnes = [("id", "NOM"), ("NOM", "nom")]
    assert any("en chaine ou en echange" in e for e in generer(r, catalogue()).erreurs)
    r[3].colonnes = [("id", "NOM"), ("NOM", "id")]
    assert any("en chaine ou en echange" in e for e in generer(r, catalogue()).erreurs)


def test_securite_par_ligne():
    cat = catalogue()
    cat.relations[("reseaux", "Canalisation AEP")].rls = True
    assert "with (security_invoker = true)" in generer(renommages(), cat).appliquer
    cat.version = 140000
    s = generer(renommages(), cat)
    assert any("securite par ligne" in e for e in s.erreurs)
    cat.relations[("reseaux", "Canalisation AEP")].rls = False
    a = generer(renommages(), cat).appliquer
    assert 'create view reseaux."Canalisation AEP" as' in a


def test_privileges_par_defaut_retires():
    cat = catalogue()
    cat.droits_defaut = {"reseaux": {"espion", "lecteurs"}, None: {"PUBLIC", "sig_admin"}, "autre": {"x"}}
    a = generer(renommages(), cat).appliquer
    vue = 'reseaux."Canalisation AEP"'
    assert f"revoke all on {vue} from PUBLIC;" in a
    assert f"revoke all on {vue} from espion;" in a
    assert f"revoke all on {vue} from lecteurs;" in a
    assert f"from x;" not in a and f"revoke all on {vue} from sig_admin;" not in a  # proprietaire garde ses droits
    # retraits avant les droits de la table
    assert a.index(f"revoke all on {vue} from lecteurs;") < a.index(f"grant select on {vue} to lecteurs;")


def test_signaler_avec_destination_sans_vue():
    r = [Renommage(1, None, "test", "essai", "archive", "essai_2024", "signaler")]
    s = generer(r, catalogue())
    assert "alter table test.essai rename to essai_2024;" in s.appliquer
    assert "alter table test.essai_2024 set schema archive;" in s.appliquer
    assert "create view" not in s.appliquer


def test_etape_intermediaire():
    # le nouveau nom est pris dans l'ancien schema : on deplace d'abord, on renomme ensuite
    cat = catalogue({("reseaux", "aep_canalisation"): RelationCat("reseaux", "aep_canalisation", "r")})
    a = generer(renommages()[:1], cat).appliquer
    assert a.index('alter table reseaux."Canalisation AEP" set schema eau;') \
        < a.index('alter table eau."Canalisation AEP" rename to aep_canalisation;')


def test_etat_mis_a_jour_par_chaque_script():
    s = generer(renommages(), catalogue(), schema_cfg="Ma correspondance")
    maj = 'update "Ma correspondance".relation set etat = {}, etat_le = now()'
    cles = "where (ancien_schema, ancienne_table) in (values ('reseaux', 'Canalisation AEP'),"
    for script, etat in ((s.appliquer, "'applique'"), (s.annuler, "'a_faire'"), (s.fin_transition, "'termine'")):
        assert maj.format(etat) in script
        assert cles in script
        assert script.index(maj.format(etat)) < script.index("commit;")
    # la relation a signaler sans destination n'est pas touchee
    assert "('test', 'essai')" not in s.appliquer
    # fin_transition : garde aussi sur les relations sans vue, avant de passer a termine
    assert "select 'ref.commune'::regclass;" in s.fin_transition


def test_relations_terminees_ignorees_mais_controlees():
    r = renommages()
    r[0].etat = "termine"
    cat = catalogue({("eau", "aep_canalisation"): RelationCat("eau", "aep_canalisation", "r", colonnes=["id"])})
    del cat.relations[("reseaux", "Canalisation AEP")]
    s = generer(r, cat)
    assert not s.erreurs
    assert "Canalisation AEP" not in s.appliquer + s.annuler + s.fin_transition
    # son nom d'arrivee reste pris
    r.append(Renommage(5, "eau", "test", "essai", "eau", "aep_canalisation", "repointer"))
    assert any("destination de plusieurs relations" in e for e in generer(r, cat).erreurs)
    # un lot entierement termine : pas d'erreur, rien a faire
    assert generer(r[:1], cat, lots=["eau"]).nb_relations == 0


def test_etat_incoherent():
    r = renommages()
    r[1].etat = "applique"
    s = generer(r, catalogue())
    assert any("reseaux.Secteur : etat applique alors que la base n'a pas change" in a for a in s.avertissements)

    cat = catalogue({("eau", "aep_canalisation"): RelationCat(
        "eau", "aep_canalisation", "r", colonnes=["id", "diametre_mm", "date_pose", "commentaire_old", "geom"])})
    cat.relations[("reseaux", "Canalisation AEP")] = RelationCat(
        "reseaux", "Canalisation AEP", "v", commentaire="Vue de transition vers eau.aep_canalisation, a supprimer")
    s = generer(renommages(), cat)
    assert any("Canalisation AEP : etat a_faire alors que la base a deja change" in a for a in s.avertissements)

def test_lock_timeout():
    s = generer(renommages(), catalogue(), lock_timeout="10s")
    for script in (s.appliquer, s.annuler, s.fin_transition):
        assert "begin;\nset local lock_timeout = '10s';" in script
    assert generer(renommages(), catalogue(), lock_timeout="10; drop table x").erreurs


def test_description():
    r = renommages()
    r[0].description = "Canalisations d'eau potable, saisie du service eau"
    cat = catalogue()
    cat.relations[("reseaux", "Canalisation AEP")].commentaire = "ancien commentaire"
    s = generer(r, cat)
    assert ("comment on table eau.aep_canalisation is 'Canalisations d''eau potable, saisie du service eau';"
            in s.appliquer)
    assert "comment on table reseaux.\"Canalisation AEP\" is 'ancien commentaire';" in s.annuler
    # sans commentaire d'origine : remis a null
    cat.relations[("reseaux", "Canalisation AEP")].commentaire = None
    assert "comment on table reseaux.\"Canalisation AEP\" is null;" in generer(r, cat).annuler
    # sans description : commentaire inchange
    assert "comment on table eau.aep_canalisation" not in generer(renommages(), catalogue()).appliquer


def test_valeurs_par_defaut_sur_la_vue_de_transition():
    cat = catalogue()
    cat.relations[("reseaux", "Canalisation AEP")].colonnes_defaut = {"gid", "Date pose"}
    a = generer(renommages(), cat).appliquer
    assert "do $defauts$" in a
    assert "from (values ('id', 'gid'), ('date_pose', 'Date pose')) as v (col, vue)" in a
    assert "a.attrelid = 'eau.aep_canalisation'::regclass" in a
    assert "execute format('alter view %s alter column %I set default %s', 'reseaux.\"Canalisation AEP\"'" in a
    # pas de bloc sans valeur par defaut
    assert "$defauts$" not in generer(renommages(), catalogue()).appliquer


def test_identite_always_et_colonnes_generees_signalees():
    cat = catalogue()
    cat.relations[("reseaux", "Canalisation AEP")].identite_toujours = {"gid"}
    cat.relations[("reseaux", "Canalisation AEP")].generees = {"longueur"}
    av = "\n".join(generer(renommages(), cat).avertissements)
    assert "identite GENERATED ALWAYS (gid)" in av
    assert "colonnes generees (longueur)" in av


def catalogue_droits() -> Catalogue:
    cat = catalogue()
    cat.droits_schemas = {
        "reseaux": SchemaCat(
            "sig_admin",
            [("lecteurs", "USAGE", False), ('"Agents SIG"', "USAGE", False)],
            [("sig_admin", "r", "lecteurs", "SELECT", False),
             ("sig_admin", "r", '"Agents SIG"', "INSERT", False),
             ("sig_admin", "r", '"Agents SIG"', "UPDATE", False),
             ("sig_admin", "S", '"Agents SIG"', "USAGE", False)]),
    }
    return cat


def test_schema_cree_avec_les_droits_du_schema_d_origine():
    s = generer(renommages(), catalogue_droits())
    assert not s.erreurs
    a = s.appliquer
    assert "create schema eau authorization sig_admin;" in a
    assert "grant usage on schema eau to lecteurs;" in a
    assert 'grant usage on schema eau to "Agents SIG";' in a
    assert 'alter default privileges for role sig_admin in schema eau grant insert, update on tables to "Agents SIG";' in a
    assert "alter default privileges for role sig_admin in schema eau grant select on tables to lecteurs;" in a
    assert 'alter default privileges for role sig_admin in schema eau grant usage on sequences to "Agents SIG";' in a
    assert a.index("create schema eau") < a.index("set schema eau")
    assert "schema eau cree avec les droits de reseaux" in "\n".join(s.avertissements)
    # les relations gardent leurs droits : aucun revoke ni grant sur la table deplacee
    assert "on eau.aep_canalisation" not in a
    assert "--   drop schema eau;" in s.annuler


def test_schema_cree_depuis_des_schemas_aux_droits_differents():
    r = renommages()
    r[2] = Renommage(3, "eau", "test", "essai", "eau", "essai", "repointer")
    cat = catalogue_droits()
    cat.droits_schemas["test"] = SchemaCat("sig_admin", [("lecteurs", "USAGE", False)])
    e = "\n".join(generer(r, cat).erreurs)
    assert "schema eau a creer : ses relations viennent de reseaux, test, dont les droits different" in e
    # memes droits : accepte
    cat.droits_schemas["test"] = cat.droits_schemas["reseaux"]
    assert not generer(r, cat).erreurs
    # droits d'un des schemas inconnus : refuse aussi
    del cat.droits_schemas["test"]
    assert generer(r, cat).erreurs


def test_schema_cree_sans_droits_connus():
    s = generer(renommages(), catalogue())
    assert "create schema if not exists eau;" in s.appliquer
    assert "schema eau cree sans droits" in "\n".join(s.avertissements)


def test_droits_sans_usage_du_schema_d_arrivee():
    cat = catalogue_droits()
    cat.schemas.add("eau")
    cat.usage = {"eau": {"lecteurs", "sig_admin"}}
    av = "\n".join(generer(renommages(), cat).avertissements)
    assert ('reseaux.Canalisation AEP : "Agents SIG" : droits sur la relation mais pas l\'usage du schema eau, '
            "plus d'acces apres le deplacement") in av
    assert "lecteurs : droits" not in av
    # schema cree : verifie avec l'usage du schema d'origine, dont il recoit les droits
    cat = catalogue_droits()
    cat.usage = {"reseaux": {"lecteurs", '"Agents SIG"', "sig_admin"}}
    assert "pas l'usage" not in "\n".join(generer(renommages(), cat).avertissements)

def test_table_sans_cle_primaire():
    cat = catalogue()
    cat.relations[("reseaux", "Canalisation AEP")].cle_primaire = False
    s = generer(renommages(), cat)
    assert "reseaux.Canalisation AEP : sans cle primaire, colonne id_reorga ajoutee" in "\n".join(s.avertissements)
    a = s.appliquer
    # gid devient id : la cle ajoutee prend le nom suivant
    assert "alter table eau.aep_canalisation add column id_reorga integer generated by default as identity primary key;" in a
    assert "comment on column eau.aep_canalisation.id_reorga is 'Cle primaire ajoutee" in a
    # ajoutee sur la table deplacee, avant la vue de transition qui ne la montre pas
    assert a.index("add column id_reorga") < a.index('create view reseaux."Canalisation AEP"')
    assert "id_reorga" not in a[a.index('create view reseaux."Canalisation AEP"'):a.index("from eau.aep_canalisation;")]
    u = s.annuler
    assert "'eau.aep_canalisation'::regclass and a.attnum > 0" in u
    assert u.index("drop column %I") < u.index("alter table eau.aep_canalisation set schema reseaux;")
    sans = generer(renommages(), catalogue())
    assert "add column" not in sans.appliquer and "drop column" not in sans.annuler


def test_cle_ajoutee_prend_le_premier_nom_libre():
    cat = catalogue()
    rel = cat.relations[("reseaux", "Canalisation AEP")]
    rel.cle_primaire = False
    rel.colonnes = rel.colonnes + ["id_reorga", "id_reorga_2"]
    s = generer(renommages(), cat)
    assert "add column id_reorga_3 integer generated by default as identity primary key;" in s.appliquer


def test_table_partitionnee_sans_cle_primaire_signalee():
    cat = catalogue()
    rel = cat.relations[("reseaux", "Canalisation AEP")]
    rel.type_objet, rel.cle_primaire = "p", False
    s = generer(renommages(), cat)
    assert "table partitionnee sans cle primaire" in "\n".join(s.avertissements)
    assert "add column" not in s.appliquer
