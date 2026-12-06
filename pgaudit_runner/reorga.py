"""Génération des scripts SQL d'une réorganisation de base, depuis les tables de correspondance.

Lit les tables de correspondance (schéma cfg_reorga par défaut, format décrit dans
qgis-pgservice-toolkit, docs/format-correspondance.md) et le catalogue de la base,
puis écrit trois scripts, sans rien exécuter :

- appliquer : renomme les colonnes, renomme et déplace les relations, crée à
  l'ancien emplacement une vue de transition qui garde les anciens noms et les
  mêmes droits, pour que les projets QGIS non repointés continuent de marcher ;
- annuler : l'inverse exact ;
- fin_transition : supprime les vues de transition, une fois les projets repointés.

Ne lit que les colonnes valables pour toutes les cibles (lignes de colonne sans
profil) : ce sont les renommages physiques. Les cibles de profil sont des vues à
créer à part ; le script signale celles qui n'existent pas.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

QUERIES_DIR = Path(__file__).resolve().parents[1] / "queries" / "reorga"
PREFIXE_TRANSITION = "Vue de transition vers "
MOT_ALTER = {"r": "table", "p": "table", "v": "view", "m": "materialized view", "f": "foreign table"}
_SIMPLE_RE = re.compile(r"^[a-z_][a-z0-9_$]*$")


# --------------------------------------------------------------------------
# Données
# --------------------------------------------------------------------------

@dataclass
class RelationCat:
    schema: str
    nom: str
    type_objet: str
    commentaire: str | None = None
    proprietaire: str | None = None  # déjà écrit comme un identifiant SQL
    colonnes: list[str] = field(default_factory=list)
    droits_colonne: bool = False
    droits: list[tuple[str, str, bool]] = field(default_factory=list)  # bénéficiaire (déjà en SQL), privilège, transmissible
    declencheurs: list[tuple[str, str]] = field(default_factory=list)  # nom, fonction


@dataclass
class Catalogue:
    relations: dict[tuple[str, str], RelationCat]
    schemas: set[str]
    mots_cles: set[str]


@dataclass
class Renommage:
    id: int
    lot: str | None
    ancien_schema: str
    ancienne_table: str
    nouveau_schema: str | None
    nouvelle_table: str | None
    action: str
    colonnes: list[tuple[str, str | None]] = field(default_factory=list)
    cibles: list[tuple[str | None, str, str]] = field(default_factory=list)  # profil, schéma, table

    @property
    def origine(self) -> tuple[str, str]:
        return (self.ancien_schema, self.ancienne_table)

    @property
    def destination(self) -> tuple[str, str] | None:
        if self.nouveau_schema is None or self.nouvelle_table is None:
            return None
        return (self.nouveau_schema, self.nouvelle_table)


@dataclass
class Scripts:
    appliquer: str = ""
    annuler: str = ""
    fin_transition: str = ""
    erreurs: list[str] = field(default_factory=list)
    avertissements: list[str] = field(default_factory=list)
    nb_relations: int = 0
    nb_colonnes: int = 0
    nb_vues: int = 0


# --------------------------------------------------------------------------
# Écriture SQL
# --------------------------------------------------------------------------

class Sql:
    """Écriture des identifiants et littéraux, comme quote_ident() et quote_literal()."""

    def __init__(self, mots_cles: set[str]):
        self.mots_cles = mots_cles

    def ident(self, nom: str) -> str:
        if _SIMPLE_RE.match(nom) and nom not in self.mots_cles:
            return nom
        return '"' + nom.replace('"', '""') + '"'

    def rel(self, schema: str, nom: str) -> str:
        return f"{self.ident(schema)}.{self.ident(nom)}"

    @staticmethod
    def litteral(texte: str) -> str:
        return "'" + texte.replace("'", "''") + "'"


def nom_lisible(schema: str, nom: str) -> str:
    return f"{schema}.{nom}"


# --------------------------------------------------------------------------
# Génération
# --------------------------------------------------------------------------

@dataclass
class _Plan:
    """Opérations d'une relation, dans l'ordre d'application."""
    r: Renommage
    type_objet: str
    colonnes: list[tuple[str, str]]          # renommages effectifs (ancien, nouveau)
    renommer_avant_deplacer: bool
    vue: list[tuple[str, str]] | None        # (colonne finale, ancien nom) ; None : pas de vue de transition
    droits: list[tuple[str, str, bool]]
    proprietaire: str | None


def generer(renommages: list[Renommage], cat: Catalogue, lots: list[str] | None = None,
            entete: str = "") -> Scripts:
    s = Scripts()
    q = Sql(cat.mots_cles)
    choisis = [r for r in renommages if not lots or r.lot in lots]
    if lots and not choisis:
        s.erreurs.append(f"aucune relation dans le(s) lot(s) {', '.join(lots)}")
        return s

    # Contrôles sur l'ensemble de la correspondance : une destination unique, pas d'enchaînement.
    origines = {r.origine: r for r in renommages}
    par_destination: dict[tuple[str, str], list[Renommage]] = {}
    for r in renommages:
        if r.destination and r.destination != r.origine:
            par_destination.setdefault(r.destination, []).append(r)
    for dest, liste in par_destination.items():
        if len(liste) > 1:
            s.erreurs.append(f"{nom_lisible(*dest)} : destination de plusieurs relations "
                             f"({', '.join(nom_lisible(*r.origine) for r in liste)})")
        autre = origines.get(dest)
        if autre is not None and autre is not liste[0]:
            s.erreurs.append(f"{nom_lisible(*dest)} : destination de {nom_lisible(*liste[0].origine)} "
                             f"et relation a renommer elle-meme (enchainement non gere)")

    plans: list[_Plan] = []
    deja: list[str] = []
    ignorees: list[str] = []
    schemas_a_creer: list[str] = []

    for r in choisis:
        ou = nom_lisible(*r.origine)
        dest = r.destination
        if dest is None:
            ignorees.append(f"{ou} : action {r.action} sans destination, rien n'est genere")
            continue
        origine = cat.relations.get(r.origine)
        arrivee = cat.relations.get(dest)
        deplacement = dest != r.origine

        if deplacement and arrivee is not None and (
            origine is None
            or (origine.type_objet == "v"
                and (origine.commentaire or "").startswith(PREFIXE_TRANSITION + nom_lisible(*dest)))
        ):
            deja.append(f"{ou} -> {nom_lisible(*dest)}")
            continue
        if origine is None:
            s.erreurs.append(f"{ou} : relation introuvable dans la base")
            continue
        if deplacement and arrivee is not None:
            s.erreurs.append(f"{ou} : {nom_lisible(*dest)} existe deja")
            continue

        # Colonnes
        effectifs: list[tuple[str, str]] = []
        finales = list(origine.colonnes)
        for ancienne, nouvelle in r.colonnes:
            if nouvelle is None:
                if ancienne in origine.colonnes:
                    s.avertissements.append(
                        f"{ou} : colonne {ancienne} sans nouveau nom, conservee "
                        f"(a masquer dans la vue cible ou a supprimer a la main)")
                continue
            if nouvelle == ancienne:
                continue
            if ancienne not in origine.colonnes:
                if nouvelle in origine.colonnes:
                    continue  # deja renommee
                s.erreurs.append(f"{ou} : colonne {ancienne} introuvable")
                continue
            effectifs.append((ancienne, nouvelle))
            finales[finales.index(ancienne)] = nouvelle
        doublons = sorted({c for c in finales if finales.count(c) > 1})
        if doublons:
            s.erreurs.append(f"{ou} : colonnes en double apres renommage : {', '.join(doublons)}")
            continue

        # Ordre renommage / déplacement : le nom intermédiaire doit être libre.
        renommer_avant = True
        if deplacement and r.ancien_schema != dest[0] and r.ancienne_table != dest[1]:
            if (r.ancien_schema, dest[1]) in cat.relations:
                if (dest[0], r.ancienne_table) in cat.relations:
                    s.erreurs.append(f"{ou} : ni {nom_lisible(r.ancien_schema, dest[1])} ni "
                                     f"{nom_lisible(dest[0], r.ancienne_table)} ne sont libres pour l'etape intermediaire")
                    continue
                renommer_avant = False

        # Vue de transition pour les relations a repointer seulement : les couches d'une
        # relation a signaler (archivee) ne sont pas repointees, elles doivent casser.
        if deplacement and r.action == "repointer":
            anciens_noms = dict(zip(finales, origine.colonnes))
            vue = [(f, anciens_noms[f]) for f in finales]
        else:
            vue = None
            if effectifs and not deplacement:
                s.avertissements.append(
                    f"{ou} : colonnes renommees sur place, sans vue de transition : les couches "
                    f"qui les utilisent sont cassees jusqu'au repointage")

        if vue is not None and origine.droits_colonne:
            s.avertissements.append(f"{ou} : droits par colonne non reportes sur la vue de transition")
        if effectifs:
            for nom_decl, fonction in origine.declencheurs:
                s.avertissements.append(
                    f"{ou} : declencheur {nom_decl} ({fonction}) : verifier les noms de colonnes dans la fonction")
        for profil, schema_c, table_c in r.cibles:
            if (schema_c, table_c) != dest and (schema_c, table_c) not in cat.relations:
                qui = f"profil {profil}" if profil else "cible par defaut"
                s.avertissements.append(
                    f"{ou} : la cible {nom_lisible(schema_c, table_c)} ({qui}) n'existe pas, "
                    f"vue a creer avant le repointage")

        if dest[0] not in cat.schemas and dest[0] not in schemas_a_creer:
            schemas_a_creer.append(dest[0])
        plans.append(_Plan(r, origine.type_objet, effectifs, renommer_avant, vue, origine.droits,
                           origine.proprietaire))

    if s.erreurs:
        return s

    s.nb_relations = len(plans)
    s.nb_colonnes = sum(len(p.colonnes) for p in plans)
    s.nb_vues = sum(1 for p in plans if p.vue is not None)
    for schema in schemas_a_creer:
        s.avertissements.append(f"schema {schema} cree : droits a poser avec le script des droits")

    notes = ([f"deja appliquee, ignoree : {d}" for d in deja] + ignorees)
    s.appliquer = _script_appliquer(plans, schemas_a_creer, q, entete, s.avertissements, notes)
    s.annuler = _script_annuler(plans, schemas_a_creer, q, entete)
    s.fin_transition = _script_fin(plans, q, entete)
    return s


def _grants(p: _Plan, vue: str) -> list[str]:
    """Droits de la relation reportés sur la vue, groupés par rôle. Ceux du propriétaire
    sont implicites."""
    par_role: dict[tuple[str, bool], list[str]] = {}
    for beneficiaire, privilege, transmissible in p.droits:
        if beneficiaire != p.proprietaire:
            par_role.setdefault((beneficiaire, transmissible), []).append(privilege.lower())
    lignes = []
    for (beneficiaire, transmissible), privileges in par_role.items():
        option = " with grant option" if transmissible else ""
        lignes.append(f"grant {', '.join(sorted(privileges))} on {vue} to {beneficiaire}{option};")
    return lignes


def _garde(q: Sql, schema: str, nom: str) -> str:
    """Arrête le script si la nouvelle relation n'existe pas (script appliquer non passé) :
    sans elle, l'ancien nom n'est pas une vue de transition et ne doit pas être supprimé."""
    return f"select {q.litteral(q.rel(schema, nom))}::regclass;  -- arret si le script appliquer n'a pas ete passe"


def _commentaires(lignes: list[str]) -> list[str]:
    return [f"--   - {l}" for l in lignes]


def _script_appliquer(plans, schemas, q: Sql, entete, avertissements, notes) -> str:
    out = [f"-- {l}" if l else "--" for l in entete.splitlines()]
    out += ["--", "-- Renomme les colonnes, renomme et deplace les relations, cree les vues de transition.",
            "-- A lancer avec : psql -d <base> -X -v ON_ERROR_STOP=1 -f <ce fichier>",
            "-- Tout passe en une transaction : une erreur annule tout."]
    if avertissements:
        out += ["--", "-- A relire avant de lancer :"] + _commentaires(avertissements)
    if notes:
        out += ["--", "-- Non traite :"] + _commentaires(notes)
    out += ["", "begin;", ""]
    for schema in schemas:
        out.append(f"create schema if not exists {q.ident(schema)};")
    if schemas:
        out.append("")

    for p in plans:
        r = p.r
        mot = MOT_ALTER[p.type_objet]
        a_s, a_t, n_s, n_t = r.ancien_schema, r.ancienne_table, r.nouveau_schema, r.nouvelle_table
        out.append(f"-- {nom_lisible(a_s, a_t)} -> {nom_lisible(n_s, n_t)}" + (f" (lot {r.lot})" if r.lot else ""))
        for ancienne, nouvelle in p.colonnes:
            out.append(f"alter {mot} {q.rel(a_s, a_t)} rename column {q.ident(ancienne)} to {q.ident(nouvelle)};")
        if p.renommer_avant_deplacer:
            if a_t != n_t:
                out.append(f"alter {mot} {q.rel(a_s, a_t)} rename to {q.ident(n_t)};")
            if a_s != n_s:
                out.append(f"alter {mot} {q.rel(a_s, n_t)} set schema {q.ident(n_s)};")
        else:
            out.append(f"alter {mot} {q.rel(a_s, a_t)} set schema {q.ident(n_s)};")
            out.append(f"alter {mot} {q.rel(n_s, a_t)} rename to {q.ident(n_t)};")
        if p.vue is not None:
            cols = ",\n       ".join(
                q.ident(f) if f == a else f"{q.ident(f)} as {q.ident(a)}" for f, a in p.vue)
            out.append(f"create view {q.rel(a_s, a_t)} as\nselect {cols}\nfrom {q.rel(n_s, n_t)};")
            texte = (f"{PREFIXE_TRANSITION}{nom_lisible(n_s, n_t)}, a supprimer apres le repointage "
                     f"des projets QGIS.")
            out.append(f"comment on view {q.rel(a_s, a_t)} is {q.litteral(texte)};")
            if p.proprietaire:
                out.append(f"alter view {q.rel(a_s, a_t)} owner to {p.proprietaire};")
            out += _grants(p, q.rel(a_s, a_t))
        out.append("")
    out += ["commit;", ""]
    return "\n".join(out)


def _script_annuler(plans, schemas, q: Sql, entete) -> str:
    out = [f"-- {l}" if l else "--" for l in entete.splitlines()]
    out += ["--", "-- Inverse du script appliquer : supprime les vues de transition, remet les anciens noms.",
            "-- A lancer avec : psql -d <base> -X -v ON_ERROR_STOP=1 -f <ce fichier>"]
    if schemas:
        out += ["--", "-- Schemas crees par le script appliquer, a supprimer a la main s'ils sont vides :"]
        out += [f"--   drop schema {q.ident(s)};" for s in schemas]
    out += ["", "begin;", ""]
    for p in reversed(plans):
        r = p.r
        mot = MOT_ALTER[p.type_objet]
        a_s, a_t, n_s, n_t = r.ancien_schema, r.ancienne_table, r.nouveau_schema, r.nouvelle_table
        out.append(f"-- {nom_lisible(n_s, n_t)} -> {nom_lisible(a_s, a_t)}")
        out.append(_garde(q, n_s, n_t))
        if p.vue is not None:
            out.append(f"drop view if exists {q.rel(a_s, a_t)};")
        if p.renommer_avant_deplacer:
            if a_s != n_s:
                out.append(f"alter {mot} {q.rel(n_s, n_t)} set schema {q.ident(a_s)};")
            if a_t != n_t:
                out.append(f"alter {mot} {q.rel(a_s, n_t)} rename to {q.ident(a_t)};")
        else:
            out.append(f"alter {mot} {q.rel(n_s, n_t)} rename to {q.ident(a_t)};")
            out.append(f"alter {mot} {q.rel(n_s, a_t)} set schema {q.ident(a_s)};")
        for ancienne, nouvelle in reversed(p.colonnes):
            out.append(f"alter {mot} {q.rel(a_s, a_t)} rename column {q.ident(nouvelle)} to {q.ident(ancienne)};")
        out.append("")
    out += ["commit;", ""]
    return "\n".join(out)


def _script_fin(plans, q: Sql, entete) -> str:
    vues = [p for p in plans if p.vue is not None]
    out = [f"-- {l}" if l else "--" for l in entete.splitlines()]
    out += ["--", "-- Supprime les vues de transition, quand plus aucun projet ne les utilise.",
            "-- Verifier avant, pour chaque vue, qu'elle n'apparait plus dans pg_stat_statements :",
            "--   select calls, query from pg_stat_statements where query ilike '%<nom de la vue>%';",
            "-- A lancer avec : psql -d <base> -X -v ON_ERROR_STOP=1 -f <ce fichier>",
            "", "begin;", ""]
    for p in vues:
        out.append(_garde(q, p.r.nouveau_schema, p.r.nouvelle_table))
        out.append(f"drop view if exists {q.rel(p.r.ancien_schema, p.r.ancienne_table)};")
    if not vues:
        out.append("-- Aucune vue de transition.")
    out += ["", "commit;", ""]
    return "\n".join(out)


# --------------------------------------------------------------------------
# Lecture en base
# --------------------------------------------------------------------------

def _requete(nom: str) -> str:
    return (QUERIES_DIR / nom).read_text(encoding="utf-8")


def charger(conn, schema_cfg: str = "cfg_reorga") -> tuple[list[Renommage], Catalogue]:
    """Lit les tables de correspondance et le catalogue. Lecture seule."""
    from psycopg import sql as pgsql
    from psycopg.rows import dict_row

    cur = conn.cursor(row_factory=dict_row)
    requete = pgsql.SQL(_requete("correspondance.sql")).format(schema=pgsql.Identifier(schema_cfg))
    renommages = [
        Renommage(
            id=l["id"], lot=l["lot"], ancien_schema=l["ancien_schema"], ancienne_table=l["ancienne_table"],
            nouveau_schema=l["nouveau_schema"], nouvelle_table=l["nouvelle_table"], action=l["action"],
            colonnes=[(a, n) for a, n in l["colonnes"]],
            cibles=[(p, s, t) for p, s, t in l["cibles"]],
        )
        for l in cur.execute(requete).fetchall()
    ]

    relations = {
        (l["schema_"], l["relation"]): RelationCat(l["schema_"], l["relation"], l["type_objet"],
                                                   l["commentaire"], l["proprietaire"])
        for l in cur.execute(_requete("relations.sql")).fetchall()
    }
    schemas = {l["schema_"] for l in cur.execute(_requete("schemas.sql")).fetchall()}
    mots_cles = {l["mot"] for l in cur.execute(_requete("mots_cles.sql")).fetchall()}

    paires = sorted({r.origine for r in renommages} | {r.destination for r in renommages if r.destination})
    params = {"schemas": [p[0] for p in paires], "relations": [p[1] for p in paires]}
    for l in cur.execute(_requete("colonnes.sql"), params).fetchall():
        rel = relations.get((l["schema_"], l["relation"]))
        if rel is not None:
            rel.colonnes.append(l["colonne"])
            rel.droits_colonne = rel.droits_colonne or l["droits_colonne"]
    for l in cur.execute(_requete("droits.sql"), params).fetchall():
        rel = relations.get((l["schema_"], l["relation"]))
        if rel is not None:
            rel.droits.append((l["beneficiaire"], l["privilege"], l["transmissible"]))
    for l in cur.execute(_requete("declencheurs.sql"), params).fetchall():
        rel = relations.get((l["schema_"], l["relation"]))
        if rel is not None:
            rel.declencheurs.append((l["declencheur"], l["fonction"]))

    return renommages, Catalogue(relations, schemas, mots_cles)
