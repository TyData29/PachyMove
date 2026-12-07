"""Génération des scripts SQL d'une réorganisation de base, depuis les tables de correspondance.

Lit les tables de correspondance (schéma reorga_cfg par défaut, format décrit dans
qgis-pgservice-toolkit, docs/format-correspondance.md) et le catalogue de la base,
puis écrit trois scripts, sans rien exécuter :

- appliquer : renomme les colonnes, renomme et déplace les relations, crée à
  l'ancien emplacement une vue de transition qui garde les anciens noms et les
  mêmes droits, pour que les projets QGIS non repointés continuent de marcher ;
- annuler : l'inverse exact ;
- fin_transition : supprime les vues de transition, une fois les projets repointés.

Chaque script met à jour l'état des relations dans la correspondance (applique, a_faire,
termine), dans sa transaction. Les relations à l'état termine ne sont plus reprises.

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
VERSION_SECURITY_INVOKER = 150000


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
    rls: bool = False  # sécurité par ligne activée


@dataclass
class Catalogue:
    relations: dict[tuple[str, str], RelationCat]
    schemas: set[str]
    mots_cles: set[str]
    version: int  # server_version_num
    # Bénéficiaires des privilèges par défaut sur les tables et vues, par schéma (None : tous).
    droits_defaut: dict[str | None, set[str]] = field(default_factory=dict)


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
    etat: str = "a_faire"  # a_faire, applique, termine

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
        """Comme quote_literal() : E'...' dès qu'il y a un antislash, pour que le texte
        soit lu de la même façon quel que soit standard_conforming_strings."""
        if "\\" in texte:
            return "E'" + texte.replace("\\", "\\\\").replace("'", "''") + "'"
        return "'" + texte.replace("'", "''") + "'"


def nom_lisible(schema: str, nom: str) -> str:
    return f"{schema}.{nom}"


def marqueur(schema: str, nom: str) -> str:
    """Début du commentaire d'une vue de transition vers schema.nom."""
    return f"{PREFIXE_TRANSITION}{nom_lisible(schema, nom)},"


def _commentaire(texte: str) -> str:
    """Ligne de commentaire SQL. Un nom peut contenir un saut de ligne : il est remplacé,
    sinon la suite du nom sortirait du commentaire."""
    return "-- " + re.sub(r"[\r\n]+", " ", texte)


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
    revoquer: list[str] = field(default_factory=list)  # bénéficiaires des privilèges par défaut à retirer de la vue
    applique: bool = False  # déjà appliqué : seulement dans annuler et fin_transition


def _ordre(r: Renommage, dest: tuple[str, str], occupes: set[tuple[str, str]]) -> bool | None:
    """Renommer avant de déplacer (True) ou l'inverse (False) : le nom intermédiaire doit
    être libre, dans un sens comme dans l'autre. None : aucun des deux n'est libre.
    occupes : noms pris au moment où la relation est traitée (catalogue et plans précédents)."""
    if r.ancien_schema == dest[0] or r.ancienne_table == dest[1]:
        return True
    if (r.ancien_schema, dest[1]) not in occupes:
        return True
    if (dest[0], r.ancienne_table) not in occupes:
        return False
    return None


def generer(renommages: list[Renommage], cat: Catalogue, lots: list[str] | None = None,
            entete: str = "", schema_cfg: str = "reorga_cfg") -> Scripts:
    """Les relations à l'état termine ne sont pas reprises dans les scripts, mais restent
    dans les contrôles (noms d'arrivée, enchaînements)."""
    s = Scripts()
    q = Sql(cat.mots_cles)
    dans_lots = [r for r in renommages if not lots or r.lot in lots]
    if lots and not dans_lots:
        s.erreurs.append(f"aucune relation dans le(s) lot(s) {', '.join(lots)}")
        return s
    choisis = [r for r in dans_lots if r.etat != "termine"]

    # Contrôles sur l'ensemble de la correspondance : une origine et une destination uniques,
    # pas d'enchaînement.
    origines: dict[tuple[str, str], Renommage] = {}
    for r in renommages:
        if r.origine in origines:
            s.erreurs.append(f"{nom_lisible(*r.origine)} : plusieurs lignes pour la meme relation")
        origines.setdefault(r.origine, r)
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
    ignorees: list[str] = []
    schemas_a_creer: list[str] = []
    # Noms pris au fil des plans : un plan peut occuper le nom intermédiaire d'un suivant.
    occupes = set(cat.relations)

    for r in choisis:
        ou = nom_lisible(*r.origine)
        dest = r.destination
        if dest is None:
            ignorees.append(f"{ou} : action {r.action} sans destination, rien n'est genere")
            continue
        anciennes = [a for a, _ in r.colonnes]
        doublons_src = sorted({a for a in anciennes if anciennes.count(a) > 1})
        if doublons_src:
            s.erreurs.append(f"{ou} : plusieurs lignes pour la colonne {', '.join(doublons_src)}")
            continue
        origine = cat.relations.get(r.origine)
        arrivee = cat.relations.get(dest)
        deplacement = dest != r.origine
        transition = (origine is not None and origine.type_objet == "v"
                      and (origine.commentaire or "").startswith(marqueur(*dest)))

        # Déjà appliqué (vue de transition à l'origine, ou origine absente) : rien à appliquer,
        # mais la relation reste dans annuler et fin_transition. La destination doit porter
        # les nouveaux noms de colonnes, sinon ce n'est pas le résultat du script appliquer.
        if deplacement and arrivee is not None and (origine is None or transition):
            renommees = [(a, n) for a, n in r.colonnes if n is not None and n != a]
            manquantes = [n for _, n in renommees if n not in arrivee.colonnes]
            if manquantes:
                constat = "vue de transition presente" if transition else "relation introuvable dans la base"
                s.erreurs.append(f"{ou} : {constat} ; {nom_lisible(*dest)} existe "
                                 f"mais sans les colonnes {', '.join(manquantes)}")
                continue
            renommer_avant = _ordre(r, dest, occupes)
            if renommer_avant is None:
                s.erreurs.append(f"{ou} : deja appliquee, mais ni {nom_lisible(r.ancien_schema, dest[1])} ni "
                                 f"{nom_lisible(dest[0], r.ancienne_table)} ne sont libres pour l'annuler")
                continue
            s.avertissements.append(f"{ou} -> {nom_lisible(*dest)} : deja appliquee, reprise seulement "
                                    f"dans annuler et fin_transition")
            if r.etat == "a_faire":
                s.avertissements.append(f"{ou} : etat a_faire alors que la base a deja change, "
                                        f"passe a applique par le script appliquer")
            effectifs = [(a, n) for a, n in renommees if n in arrivee.colonnes and a not in arrivee.colonnes]
            plans.append(_Plan(r, arrivee.type_objet, effectifs, renommer_avant, [] if transition else None,
                               [], None, applique=True))
            continue
        if origine is None:
            s.erreurs.append(f"{ou} : relation introuvable dans la base")
            continue
        if deplacement and arrivee is not None:
            s.erreurs.append(f"{ou} : {nom_lisible(*dest)} existe deja")
            continue

        # Colonnes
        effectifs: list[tuple[str, str]] = []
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
        # Une colonne renommée vers le nom d'une autre colonne renommée (a -> b et b -> c,
        # ou échange) demanderait un nom temporaire : refusé.
        renommees = {a for a, _ in effectifs}
        chaines = sorted(n for _, n in effectifs if n in renommees)
        if chaines:
            s.erreurs.append(f"{ou} : renommage de colonnes en chaine ou en echange non gere : {', '.join(chaines)}")
            continue
        nouveaux = dict(effectifs)
        finales = [nouveaux.get(c, c) for c in origine.colonnes]
        doublons = sorted({c for c in finales if finales.count(c) > 1})
        if doublons:
            s.erreurs.append(f"{ou} : colonnes en double apres renommage : {', '.join(doublons)}")
            continue

        if deplacement and dest in occupes:
            s.erreurs.append(f"{ou} : {nom_lisible(*dest)} est pris par une relation traitee avant")
            continue
        renommer_avant = _ordre(r, dest, occupes)
        if renommer_avant is None:
            s.erreurs.append(f"{ou} : ni {nom_lisible(r.ancien_schema, dest[1])} ni "
                             f"{nom_lisible(dest[0], r.ancienne_table)} ne sont libres pour l'etape intermediaire")
            continue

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

        revoquer: list[str] = []
        if vue is not None:
            if origine.rls and cat.version < VERSION_SECURITY_INVOKER:
                s.erreurs.append(f"{ou} : securite par ligne activee ; avant PostgreSQL 15, la vue de transition "
                                 f"la contournerait (pas de security_invoker)")
                continue
            if origine.droits_colonne:
                s.avertissements.append(f"{ou} : droits par colonne non reportes sur la vue de transition")
            defaut = cat.droits_defaut.get(r.ancien_schema, set()) | cat.droits_defaut.get(None, set())
            revoquer = sorted(defaut - {origine.proprietaire})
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

        if r.etat == "applique" and (deplacement or effectifs):
            s.avertissements.append(f"{ou} : etat applique alors que la base n'a pas change "
                                    f"(correspondance copiee depuis une autre base ?)")
        if dest[0] not in cat.schemas and dest[0] not in schemas_a_creer:
            schemas_a_creer.append(dest[0])
        plans.append(_Plan(r, origine.type_objet, effectifs, renommer_avant, vue, origine.droits,
                           origine.proprietaire, revoquer))
        if deplacement:
            occupes.add(dest)
            if vue is None:
                occupes.discard(r.origine)

    if s.erreurs:
        return s

    a_appliquer = [p for p in plans if not p.applique]
    s.nb_relations = len(a_appliquer)
    s.nb_colonnes = sum(len(p.colonnes) for p in a_appliquer)
    s.nb_vues = sum(1 for p in a_appliquer if p.vue is not None)
    for schema in schemas_a_creer:
        s.avertissements.append(f"schema {schema} cree : droits a poser avec le script des droits")

    s.appliquer = _script_appliquer(a_appliquer, schemas_a_creer, q, entete, s.avertissements, ignorees,
                                    cat.version >= VERSION_SECURITY_INVOKER,
                                    _maj_etat(q, schema_cfg, plans, "applique"))
    s.annuler = _script_annuler(plans, schemas_a_creer, q, entete, _maj_etat(q, schema_cfg, plans, "a_faire"))
    s.fin_transition = _script_fin(plans, q, entete, _maj_etat(q, schema_cfg, plans, "termine"))
    return s


def _maj_etat(q: Sql, schema_cfg: str, plans: list[_Plan], etat: str) -> list[str]:
    """Mise à jour de l'état des relations traitées, dans la transaction du script.
    Les relations sont désignées par leur nom actuel, pas par leur id : le script reste
    juste sur une copie de la correspondance."""
    if not plans:
        return []
    cles = ",\n       ".join(f"({q.litteral(p.r.ancien_schema)}, {q.litteral(p.r.ancienne_table)})" for p in plans)
    return [_commentaire(f"Etat {etat} dans la correspondance"),
            f"update {q.ident(schema_cfg)}.relation set etat = {q.litteral(etat)}, etat_le = now()\n"
            f"where (ancien_schema, ancienne_table) in (values {cles});", ""]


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


def _garde_vue(q: Sql, r: Renommage) -> str:
    """Arrête le script si l'ancien nom existe mais n'est pas la vue de transition vers la
    nouvelle relation (commentaire posé par le script appliquer) : il ne doit pas être supprimé."""
    ancien = q.litteral(q.rel(r.ancien_schema, r.ancienne_table))
    attendu = marqueur(r.nouveau_schema, r.nouvelle_table)
    message = f"{nom_lisible(r.ancien_schema, r.ancienne_table)} n'est pas la vue de transition attendue ({attendu}) : arret"
    corps = (f"begin\n"
             f"  if to_regclass({ancien}) is not null\n"
             f"     and not starts_with(coalesce(obj_description(to_regclass({ancien}), 'pg_class'), ''), "
             f"{q.litteral(attendu)}) then\n"
             f"    raise exception '%', {q.litteral(message)};\n"
             f"  end if;\n"
             f"end\n")
    tag = "$garde$"
    while tag in corps:  # un nom qui contiendrait le délimiteur
        tag = tag[:-1] + "_$"
    return f"do {tag}\n{corps}{tag};"


def _commentaires(lignes: list[str]) -> list[str]:
    return [_commentaire(f"  - {l}") for l in lignes]


def _script_appliquer(plans, schemas, q: Sql, entete, avertissements, notes, invoker: bool, maj: list[str]) -> str:
    out = [_commentaire(l) if l else "--" for l in entete.splitlines()]
    out += ["--", "-- Renomme les colonnes, renomme et deplace les relations, cree les vues de transition.",
            "-- Passe les relations traitees a l'etat applique dans la correspondance.",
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
        out.append(_commentaire(f"{nom_lisible(a_s, a_t)} -> {nom_lisible(n_s, n_t)}" + (f" (lot {r.lot})" if r.lot else "")))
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
            # security_invoker : droits et sécurité par ligne vérifiés pour l'utilisateur, comme sur la table.
            options = " with (security_invoker = true)" if invoker else ""
            out.append(f"create view {q.rel(a_s, a_t)}{options} as\nselect {cols}\nfrom {q.rel(n_s, n_t)};")
            texte = f"{marqueur(n_s, n_t)} a supprimer apres le repointage des projets QGIS."
            out.append(f"comment on view {q.rel(a_s, a_t)} is {q.litteral(texte)};")
            if p.proprietaire:
                out.append(f"alter view {q.rel(a_s, a_t)} owner to {p.proprietaire};")
            # Privilèges par défaut reçus à la création : retirés, seuls ceux de la table sont reportés.
            out += [f"revoke all on {q.rel(a_s, a_t)} from {b};" for b in p.revoquer]
            out += _grants(p, q.rel(a_s, a_t))
        out.append("")
    out += maj + ["commit;", ""]
    return "\n".join(out)


def _script_annuler(plans, schemas, q: Sql, entete, maj: list[str]) -> str:
    out = [_commentaire(l) if l else "--" for l in entete.splitlines()]
    out += ["--", "-- Inverse du script appliquer : supprime les vues de transition, remet les anciens noms.",
            "-- Remet les relations a l'etat a_faire dans la correspondance.",
            "-- A lancer avec : psql -d <base> -X -v ON_ERROR_STOP=1 -f <ce fichier>"]
    if schemas:
        out += ["--", "-- Schemas crees par le script appliquer, a supprimer a la main s'ils sont vides :"]
        out += [_commentaire(f"  drop schema {q.ident(s)};") for s in schemas]
    out += ["", "begin;", ""]
    for p in reversed(plans):
        r = p.r
        mot = MOT_ALTER[p.type_objet]
        a_s, a_t, n_s, n_t = r.ancien_schema, r.ancienne_table, r.nouveau_schema, r.nouvelle_table
        out.append(_commentaire(f"{nom_lisible(n_s, n_t)} -> {nom_lisible(a_s, a_t)}"))
        out.append(_garde(q, n_s, n_t))
        if p.vue is not None:
            out.append(_garde_vue(q, r))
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
    out += maj + ["commit;", ""]
    return "\n".join(out)


def _script_fin(plans, q: Sql, entete, maj: list[str]) -> str:
    out = [_commentaire(l) if l else "--" for l in entete.splitlines()]
    out += ["--", "-- Supprime les vues de transition, quand plus aucun projet ne les utilise.",
            "-- Passe les relations a l'etat termine dans la correspondance.",
            "-- Verifier avant, pour chaque vue, qu'elle n'apparait plus dans pg_stat_statements :",
            "--   select calls, query from pg_stat_statements where query ilike '%<nom de la vue>%';",
            "-- A lancer avec : psql -d <base> -X -v ON_ERROR_STOP=1 -f <ce fichier>",
            "", "begin;", ""]
    # Garde sur toutes les relations, avec ou sans vue : l'état termine ne doit pas être
    # posé avant le passage du script appliquer.
    for p in plans:
        out.append(_garde(q, p.r.nouveau_schema, p.r.nouvelle_table))
        if p.vue is not None:
            out.append(_garde_vue(q, p.r))
            out.append(f"drop view if exists {q.rel(p.r.ancien_schema, p.r.ancienne_table)};")
    if not any(p.vue is not None for p in plans):
        out.append("-- Aucune vue de transition.")
    out += [""] + maj + ["commit;", ""]
    return "\n".join(out)


# --------------------------------------------------------------------------
# Lecture en base
# --------------------------------------------------------------------------

def _requete(nom: str) -> str:
    return (QUERIES_DIR / nom).read_text(encoding="utf-8")


def verifier_format(cur, schema_cfg: str) -> None:
    """Arrête si les tables de correspondance manquent ou n'ont pas la colonne etat (format 2)."""
    ligne = cur.execute(
        "select to_regclass(format('%%I.relation', %(s)s::text)) is not null as tables, "
        "exists (select 1 from pg_attribute where attrelid = to_regclass(format('%%I.relation', %(s)s::text)) "
        "and attname = 'etat' and not attisdropped) as etat",
        {"s": schema_cfg}).fetchone()
    if not ligne["tables"]:
        raise RuntimeError(f"tables de correspondance absentes : creer le schema {schema_cfg} "
                           f"avec sql/correspondance.sql (qgis-pgservice-toolkit)")
    if not ligne["etat"]:
        raise RuntimeError(f"colonne etat absente de {schema_cfg}.relation : relancer sql/correspondance.sql "
                           f"(qgis-pgservice-toolkit, format 2), qui l'ajoute sans toucher aux donnees")


def charger(conn, schema_cfg: str = "reorga_cfg") -> tuple[list[Renommage], Catalogue]:
    """Lit les tables de correspondance et le catalogue. Lecture seule."""
    from psycopg import sql as pgsql
    from psycopg.rows import dict_row

    cur = conn.cursor(row_factory=dict_row)
    verifier_format(cur, schema_cfg)
    requete = pgsql.SQL(_requete("correspondance.sql")).format(schema=pgsql.Identifier(schema_cfg))
    renommages = [
        Renommage(
            id=l["id"], lot=l["lot"], ancien_schema=l["ancien_schema"], ancienne_table=l["ancienne_table"],
            nouveau_schema=l["nouveau_schema"], nouvelle_table=l["nouvelle_table"], action=l["action"],
            colonnes=[(a, n) for a, n in l["colonnes"]],
            cibles=[(p, s, t) for p, s, t in l["cibles"]],
            etat=l["etat"],
        )
        for l in cur.execute(requete).fetchall()
    ]

    relations = {
        (l["schema_"], l["relation"]): RelationCat(l["schema_"], l["relation"], l["type_objet"],
                                                   l["commentaire"], l["proprietaire"], rls=l["rls"])
        for l in cur.execute(_requete("relations.sql")).fetchall()
    }
    schemas = {l["schema_"] for l in cur.execute(_requete("schemas.sql")).fetchall()}
    mots_cles = {l["mot"] for l in cur.execute(_requete("mots_cles.sql")).fetchall()}
    version = cur.execute(_requete("version.sql")).fetchone()["version"]
    droits_defaut: dict[str | None, set[str]] = {}
    for l in cur.execute(_requete("droits_defaut.sql")).fetchall():
        droits_defaut.setdefault(l["schema_"], set()).add(l["beneficiaire"])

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

    return renommages, Catalogue(relations, schemas, mots_cles, version, droits_defaut)
