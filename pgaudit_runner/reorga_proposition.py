"""Proposition de correspondance pour une réorganisation de base, schéma par schéma.

Lit le catalogue et les tables de correspondance (schéma reorga_cfg par défaut, format
décrit dans qgis-pgservice-toolkit, docs/format-correspondance.md), puis écrit un script
SQL qui ajoute aux tables de correspondance une ligne par relation des schémas demandés,
sans rien exécuter :

- relation : schéma d'arrivée donné, nom normalisé (minuscules, sans accent, un seul _) ;
- colonne : une ligne par colonne dont le nom change à la normalisation.

Les relations déjà présentes dans la correspondance ne sont pas reprises : le script se
relance sans écraser les corrections. Les points à vérifier (nom trop long, date dans le
nom, nom de travail, nom en double...) sont notés dans relation.commentaire.

Le schéma d'arrivée est donné directement (--source schema=arrivee), ou calculé par un
fichier de règles (--regles) : thème et étape de chaque schéma, forme du nom
("{theme}_{etape}" ou "{etape}_{theme}"), exceptions table par table. Voir lire_regles().
"""
from __future__ import annotations

import fnmatch
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .reorga import Sql, _commentaire, nom_lisible

LONGUEUR_MAX = 30
_LIGATURES = {"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE", "ß": "ss"}
_DATE_RE = re.compile(r"(?<!\d)(19|20)\d{2}(?![\da-z])")  # 2000eme : une échelle, pas une année
_VERSION_RE = re.compile(r"(^|_)v\d+($|_)")
MOTS_TRAVAIL = {
    "test", "tests", "tmp", "temp", "old", "copie", "copy", "bak", "backup", "sauv", "sauvegarde",
    "essai", "suppr", "brouillon", "ancien", "new", "nouveau", "a_suppr", "travail", "provisoire",
}
TYPES = {"v": "vue", "m": "vue materialisee", "f": "table etrangere", "p": "table partitionnee"}


@dataclass
class RelationSource:
    schema: str
    nom: str
    type_objet: str
    colonnes: list[str] = field(default_factory=list)
    partition: bool = False  # partition d'une table partitionnée : non proposée


@dataclass
class RegleTable:
    """Exception pour les tables d'un schéma source dont le nom correspond au motif."""
    motif: str                                     # nom exact ou jokers * et ?, casse comprise
    arrivee: str | None = None                     # schéma d'arrivée, à la place de celui du schéma
    nom: str | None = None                         # nom d'arrivée, à la place du nom normalisé
    remplacee_par: tuple[str, str] | None = None   # relation (schéma, nom actuels) qui la remplace


@dataclass
class Source:
    schema: str
    arrivee: str | None = None
    tables: list[RegleTable] = field(default_factory=list)

    def regle(self, nom: str) -> RegleTable | None:
        return next((t for t in self.tables if fnmatch.fnmatchcase(nom, t.motif)), None)


@dataclass
class Proposee:
    lot: str
    schema: str
    nom: str
    nouveau_schema: str
    nouvelle_table: str
    colonnes: list[tuple[str, str]]
    remarques: list[str]
    cible: tuple[str, str] | None = None  # cible par défaut des couches, si ce n'est pas la destination


@dataclass
class Proposition:
    relations: list[Proposee] = field(default_factory=list)
    deja: list[str] = field(default_factory=list)       # déjà dans la correspondance
    ignorees: list[str] = field(default_factory=list)   # partitions
    erreurs: list[str] = field(default_factory=list)
    inutilisees: list[str] = field(default_factory=list)  # exceptions de table sans aucune table

    @property
    def nb_colonnes(self) -> int:
        return sum(len(p.colonnes) for p in self.relations)


def normaliser(nom: str) -> str:
    """Nom selon la charte : minuscules, lettres sans accent, chiffres et un seul _."""
    s = "".join(_LIGATURES.get(c, c) for c in nom)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "sans_nom"


def remarques_nom(nom: str) -> list[str]:
    """Points de la charte que le nom normalisé ne respecte pas."""
    r = []
    if len(nom) > LONGUEUR_MAX:
        r.append(f"plus de {LONGUEUR_MAX} caracteres")
    if nom[0].isdigit():
        r.append("commence par un chiffre")
    if _DATE_RE.search(nom) or _VERSION_RE.search(nom):
        r.append("date ou version dans le nom")
    mots = set(nom.split("_"))
    travail = sorted(m for m in MOTS_TRAVAIL if m in mots or ("_" in m and m in nom))
    if travail:
        r.append(f"nom de travail ? ({', '.join(travail)})")
    return r


def nom_schema(forme: str, theme: str, etape: str | None) -> str:
    """Nom d'un schéma selon la forme de la charte : "{theme}_{etape}" donne hydro_ref,
    "{etape}_{theme}" donne ref_hydro. Sans étape, le thème seul."""
    return normaliser(forme.format(theme=theme, etape=etape or ""))


def _texte(valeur, ou: str) -> str | None:
    if valeur is None:
        return None
    if not isinstance(valeur, str) or not valeur.strip():
        raise ValueError(f"{ou} : texte attendu")
    return valeur


def lire_regles(chemin: Path) -> tuple[list[Source], str | None]:
    """Lit un fichier de règles de nommage (YAML) :

        forme_schema: "{theme}_{etape}"   # ou "{etape}_{theme}"
        lot: referentiels                 # facultatif
        schemas:
          BDTOPO: {theme: bd_topo, etape: ref}
          referentiel:
            theme: limites_administratives
            etape: ref
            tables:                       # examinées dans l'ordre, la première qui correspond
              - {motif: "CC_REF_VOI_*", theme: voirie}
              - {motif: "Zones_urbanisées", theme: sol_occupation, nom: zone_urbanisee}
              - {motif: limite_terre_mer, remplacee_par: BDTOPO.limite_terre_mer}

    Une exception de table hérite de l'étape de son schéma, sauf si elle en donne une.
    remplacee_par : la table reste où elle est, ses couches sont repointées vers la
    destination de la relation donnée (schéma.nom actuels), puis elle se supprime à la main."""
    import yaml

    donnees = yaml.safe_load(Path(chemin).read_text(encoding="utf-8")) or {}
    if not isinstance(donnees, dict):
        raise ValueError(f"{chemin} : dictionnaire attendu")
    forme = _texte(donnees.get("forme_schema"), "forme_schema") or "{theme}_{etape}"
    if "{theme}" not in forme:
        raise ValueError("forme_schema doit contenir {theme}")
    try:
        forme.format(theme="t", etape="e")
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError(f"forme_schema {forme!r} : seuls {{theme}} et {{etape}} sont permis") from exc
    lot = _texte(donnees.get("lot"), "lot")
    schemas = donnees.get("schemas")
    if not isinstance(schemas, dict) or not schemas:
        raise ValueError("schemas : au moins un schema attendu")

    sources = []
    for schema, regle in schemas.items():
        if not isinstance(regle, dict):
            raise ValueError(f"schemas.{schema} : dictionnaire attendu (theme, etape, tables)")
        theme = _texte(regle.get("theme"), f"schemas.{schema}.theme") or normaliser(str(schema))
        etape = _texte(regle.get("etape"), f"schemas.{schema}.etape")
        tables = []
        for i, t in enumerate(regle.get("tables") or [], 1):
            ou = f"schemas.{schema}.tables[{i}]"
            if not isinstance(t, dict) or not t.get("motif"):
                raise ValueError(f"{ou} : motif attendu")
            remplacee = _texte(t.get("remplacee_par"), f"{ou}.remplacee_par")
            if remplacee is not None:
                s_r, point, n_r = remplacee.partition(".")
                if not point or not s_r or not n_r:
                    raise ValueError(f"{ou}.remplacee_par : attendu schema.nom")
                if set(t) & {"theme", "etape", "nom"}:
                    raise ValueError(f"{ou} : remplacee_par ne se combine pas avec theme, etape ou nom")
                tables.append(RegleTable(str(t["motif"]), remplacee_par=(s_r, n_r)))
                continue
            arrivee = None
            if "theme" in t or "etape" in t:
                arrivee = nom_schema(forme, _texte(t.get("theme"), f"{ou}.theme") or theme,
                                     _texte(t.get("etape"), f"{ou}.etape") if "etape" in t else etape)
            tables.append(RegleTable(str(t["motif"]), arrivee=arrivee, nom=_texte(t.get("nom"), f"{ou}.nom")))
        sources.append(Source(str(schema), nom_schema(forme, theme, etape), tables))
    return sources, lot


def _libre(nom: str, pris: set[str]) -> str:
    if nom not in pris:
        return nom
    i = 2
    while f"{nom}_{i}" in pris:
        i += 1
    return f"{nom}_{i}"


def proposer(sources: list[Source | tuple[str, str | None]], relations: dict[tuple[str, str], RelationSource],
             existantes: set[tuple[str, str]] | dict[tuple[str, str], tuple[str, str] | None],
             destinations: set[tuple[str, str]], lot: str | None = None) -> Proposition:
    """sources : Source, ou (schéma actuel, schéma d'arrivée) ; arrivée vide : nom du schéma
    normalisé. relations : toutes les relations de la base. existantes : origines déjà dans
    la correspondance (dictionnaire : avec leur destination, pour retrouver la destination
    d'une relation qui en remplace une autre). destinations : arrivées déjà dans la
    correspondance."""
    prop = Proposition()
    sources = [s if isinstance(s, Source) else Source(s[0], s[1]) for s in sources]
    schemas_base = {s for s, _ in relations}
    # Noms pris par schéma d'arrivée : relations de la base et arrivées déjà prévues.
    pris: dict[str, set[str]] = {}
    for s, n in set(relations) | destinations:
        pris.setdefault(s, set()).add(n)
    remplacees: list[tuple[Proposee, tuple[str, str]]] = []

    vus = set()
    for src in sources:
        source = src.schema
        if source in vus:
            prop.erreurs.append(f"schema {source} demande deux fois")
            continue
        vus.add(source)
        if source not in schemas_base:
            prop.erreurs.append(f"schema {source} introuvable (ou vide)")
            continue
        defaut = src.arrivee or normaliser(source)
        if defaut != normaliser(defaut):
            prop.erreurs.append(f"schema d'arrivee {defaut} hors charte (attendu : {normaliser(defaut)})")
            continue
        motifs_utiles = set()
        for (s, n), rel in sorted(relations.items()):
            if s != source:
                continue
            regle = src.regle(n)
            if regle is not None:
                motifs_utiles.add(regle.motif)
            if rel.partition:
                prop.ignorees.append(f"{nom_lisible(s, n)} : partition, a ajouter a la main si elle change de schema")
                continue
            if (s, n) in existantes:
                prop.deja.append(nom_lisible(s, n))
                continue
            remarques = []
            if rel.type_objet in TYPES:
                remarques.append(TYPES[rel.type_objet])

            if regle is not None and regle.remplacee_par is not None:
                remarques.append(f"remplacee par {nom_lisible(*regle.remplacee_par)} : couches repointees vers "
                                 f"elle, colonnes a comparer, table a supprimer apres le repointage")
                p = Proposee(lot or defaut, s, n, s, n, [], remarques)
                prop.relations.append(p)
                remplacees.append((p, regle.remplacee_par))
                continue

            cible = (regle.arrivee if regle else None) or defaut
            propose = normaliser(n)
            if regle is not None and regle.nom is not None:
                if regle.nom != normaliser(regle.nom):
                    prop.erreurs.append(f"{nom_lisible(s, n)} : nom {regle.nom} hors charte "
                                        f"(attendu : {normaliser(regle.nom)})")
                    continue
                propose = regle.nom
            pris_cible = pris.setdefault(cible, set())
            if (cible, propose) == (s, n):
                nouveau = propose  # déjà au bon endroit et au bon nom
            else:
                nouveau = _libre(propose, pris_cible)
                if nouveau != propose:
                    remarques.append(f"{cible}.{propose} deja pris")
            pris_cible.add(nouveau)
            remarques += remarques_nom(nouveau)

            colonnes: list[tuple[str, str]] = []
            normes = [normaliser(c) for c in rel.colonnes]
            doublons = sorted({c for c in normes if normes.count(c) > 1})
            if doublons:
                remarques.append(f"colonnes en double apres normalisation, non renommees : {', '.join(doublons)}")
            for c, nc in zip(rel.colonnes, normes):
                if nc != c and nc not in doublons:
                    colonnes.append((c, nc))
            prop.relations.append(Proposee(lot or cible, s, n, cible, nouveau, colonnes, remarques))
        for t in src.tables:
            if t.motif not in motifs_utiles:
                prop.inutilisees.append(f"{source} : aucune table ne correspond au motif {t.motif}")

    # Cible des relations remplacées : la destination de la relation qui les remplace,
    # proposée ici, déjà dans la correspondance, ou son nom actuel si elle ne bouge pas.
    proposees = {(p.schema, p.nom): (p.nouveau_schema, p.nouvelle_table) for p in prop.relations}
    deja = existantes if isinstance(existantes, dict) else {}
    for p, (s_r, n_r) in remplacees:
        if (s_r, n_r) in proposees:
            p.cible = proposees[(s_r, n_r)]
        elif deja.get((s_r, n_r)):
            p.cible = deja[(s_r, n_r)]
        elif (s_r, n_r) in relations:
            p.cible = (s_r, n_r)
        else:
            prop.erreurs.append(f"{nom_lisible(p.schema, p.nom)} : remplacee par {nom_lisible(s_r, n_r)}, "
                                f"introuvable dans la base")
    return prop


def script(prop: Proposition, schema_cfg: str, mots_cles: set[str], entete: str = "") -> str:
    q = Sql(mots_cles)
    cfg = q.ident(schema_cfg)
    out = [_commentaire(l) if l else "--" for l in entete.splitlines()]
    out += ["--", "-- Ajoute aux tables de correspondance une ligne par relation, et ses colonnes a renommer.",
            "-- Une relation deja presente n'est pas modifiee : le script se relance sans risque.",
            "-- A lancer avec : psql -d <base> -X -v ON_ERROR_STOP=1 -f <ce fichier>"]
    if prop.deja:
        out += ["--", "-- Deja dans la correspondance, non reprises :"] + [_commentaire(f"  - {d}") for d in prop.deja]
    if prop.ignorees:
        out += ["--", "-- Non reprises :"] + [_commentaire(f"  - {d}") for d in prop.ignorees]
    out += ["", "begin;", ""]
    for p in prop.relations:
        note = "; ".join(p.remarques) if p.remarques else None
        out.append(_commentaire(f"{nom_lisible(p.schema, p.nom)} -> {nom_lisible(p.nouveau_schema, p.nouvelle_table)}"
                                + (f" : {note}" if note else "")))
        valeurs = ", ".join([q.litteral(p.lot), q.litteral(p.schema), q.litteral(p.nom),
                             q.litteral(p.nouveau_schema), q.litteral(p.nouvelle_table),
                             q.litteral(note) if note else "null"])
        insert_rel = (f"insert into {cfg}.relation (lot, ancien_schema, ancienne_table, nouveau_schema, "
                      f"nouvelle_table, commentaire)\nvalues ({valeurs})\n"
                      f"on conflict (ancien_schema, ancienne_table) do nothing")
        if p.cible:
            out.append(f"with r as (\n{insert_rel}\nreturning id\n)\n"
                       f"insert into {cfg}.cible (relation_id, nouveau_schema, nouvelle_table)\n"
                       f"select r.id, {q.litteral(p.cible[0])}, {q.litteral(p.cible[1])} from r;")
        elif p.colonnes:
            lignes = ",\n        ".join(f"({q.litteral(a)}, {q.litteral(n)})" for a, n in p.colonnes)
            out.append(f"with r as (\n{insert_rel}\nreturning id\n)\n"
                       f"insert into {cfg}.colonne (relation_id, ancienne_colonne, nouvelle_colonne)\n"
                       f"select r.id, c.ancienne, c.nouvelle\n"
                       f"from r, (values {lignes}) as c (ancienne, nouvelle);")
        else:
            out.append(insert_rel + ";")
        out.append("")
    out += ["commit;", ""]
    return "\n".join(out)


# --------------------------------------------------------------------------
# Lecture en base
# --------------------------------------------------------------------------

def charger(conn, schema_cfg: str = "reorga_cfg"):
    """Relations de la base avec leurs colonnes, et contenu actuel de la correspondance.
    Lecture seule."""
    from psycopg import sql as pgsql
    from psycopg.rows import dict_row

    from .reorga import _requete, verifier_format

    cur = conn.cursor(row_factory=dict_row)
    verifier_format(cur, schema_cfg)
    relations = {
        (l["schema_"], l["relation"]): RelationSource(l["schema_"], l["relation"], l["type_objet"],
                                                      partition=l["partition"])
        for l in cur.execute(_requete("relations.sql")).fetchall()
    }
    paires = sorted(relations)
    params = {"schemas": [p[0] for p in paires], "relations": [p[1] for p in paires]}
    for l in cur.execute(_requete("colonnes.sql"), params).fetchall():
        rel = relations.get((l["schema_"], l["relation"]))
        if rel is not None:
            rel.colonnes.append(l["colonne"])
    requete = pgsql.SQL("select ancien_schema, ancienne_table, nouveau_schema, nouvelle_table "
                        "from {schema}.relation").format(schema=pgsql.Identifier(schema_cfg))
    existantes: dict[tuple[str, str], tuple[str, str] | None] = {}
    destinations = set()
    for l in cur.execute(requete).fetchall():
        dest = None
        if l["nouveau_schema"] and l["nouvelle_table"]:
            dest = (l["nouveau_schema"], l["nouvelle_table"])
            destinations.add(dest)
        existantes[(l["ancien_schema"], l["ancienne_table"])] = dest
    mots_cles = {l["mot"] for l in cur.execute(_requete("mots_cles.sql")).fetchall()}
    return relations, existantes, destinations, mots_cles
