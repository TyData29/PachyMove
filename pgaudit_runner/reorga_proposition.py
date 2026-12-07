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
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .reorga import Sql, _commentaire, nom_lisible

LONGUEUR_MAX = 30
_LIGATURES = {"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE", "ß": "ss"}
_DATE_RE = re.compile(r"(?<!\d)(19|20)\d{2}(?!\d)")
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
class Proposee:
    lot: str
    schema: str
    nom: str
    nouveau_schema: str
    nouvelle_table: str
    colonnes: list[tuple[str, str]]
    remarques: list[str]


@dataclass
class Proposition:
    relations: list[Proposee] = field(default_factory=list)
    deja: list[str] = field(default_factory=list)       # déjà dans la correspondance
    ignorees: list[str] = field(default_factory=list)   # partitions
    erreurs: list[str] = field(default_factory=list)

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


def _libre(nom: str, pris: set[str]) -> str:
    if nom not in pris:
        return nom
    i = 2
    while f"{nom}_{i}" in pris:
        i += 1
    return f"{nom}_{i}"


def proposer(sources: list[tuple[str, str | None]], relations: dict[tuple[str, str], RelationSource],
             existantes: set[tuple[str, str]], destinations: set[tuple[str, str]],
             lot: str | None = None) -> Proposition:
    """sources : (schéma actuel, schéma d'arrivée), arrivée vide : nom du schéma normalisé.
    relations : toutes les relations de la base. existantes : origines déjà dans la
    correspondance. destinations : arrivées déjà dans la correspondance."""
    prop = Proposition()
    schemas_base = {s for s, _ in relations}
    # Noms pris par schéma d'arrivée : relations de la base et arrivées déjà prévues.
    pris: dict[str, set[str]] = {}
    for s, n in set(relations) | destinations:
        pris.setdefault(s, set()).add(n)

    vus = set()
    for source, arrivee in sources:
        if source in vus:
            prop.erreurs.append(f"schema {source} demande deux fois")
            continue
        vus.add(source)
        if source not in schemas_base:
            prop.erreurs.append(f"schema {source} introuvable (ou vide)")
            continue
        cible = arrivee or normaliser(source)
        if cible != normaliser(cible):
            prop.erreurs.append(f"schema d'arrivee {cible} hors charte (attendu : {normaliser(cible)})")
            continue
        pris_cible = pris.setdefault(cible, set())
        for (s, n), rel in sorted(relations.items()):
            if s != source:
                continue
            if rel.partition:
                prop.ignorees.append(f"{nom_lisible(s, n)} : partition, a ajouter a la main si elle change de schema")
                continue
            if (s, n) in existantes:
                prop.deja.append(nom_lisible(s, n))
                continue
            remarques = []
            if rel.type_objet in TYPES:
                remarques.append(TYPES[rel.type_objet])
            propose = normaliser(n)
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
        if p.colonnes:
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

    from .reorga import _requete

    cur = conn.cursor(row_factory=dict_row)
    if not cur.execute("select to_regclass(%s) is not null as ok",
                       [pgsql.Identifier(schema_cfg, "relation").as_string(conn)]).fetchone()["ok"]:
        raise RuntimeError(f"tables de correspondance absentes : creer le schema {schema_cfg} "
                           f"avec sql/correspondance.sql (qgis-pgservice-toolkit)")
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
    existantes, destinations = set(), set()
    for l in cur.execute(requete).fetchall():
        existantes.add((l["ancien_schema"], l["ancienne_table"]))
        if l["nouveau_schema"] and l["nouvelle_table"]:
            destinations.add((l["nouveau_schema"], l["nouvelle_table"]))
    mots_cles = {l["mot"] for l in cur.execute(_requete("mots_cles.sql")).fetchall()}
    return relations, existantes, destinations, mots_cles
