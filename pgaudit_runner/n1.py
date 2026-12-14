"""Corrections du nettoyage N1 : index spatiaux manquants et géométries invalides.

Lit le catalogue, sans rien modifier, et écrit des scripts SQL à relire puis à
passer avec psql.

- index_spatiaux : un CREATE INDEX CONCURRENTLY par colonne géométrique sans
  index spatial valide. La saisie continue pendant la création. Le script se
  passe hors transaction (psql sans -1). index_spatiaux_annuler supprime les
  index créés.
- geometries_detecter : note chaque géométrie invalide dans la table
  d'anomalies <schéma>.geometrie_anomalie, avec la clé de la ligne, la raison,
  la géométrie d'origine, la géométrie corrigée (ST_MakeValid, ramenée au type
  de la colonne), l'écart de surface ou de longueur et la provenance. Rien
  n'est modifié dans les tables. Se rejoue : une anomalie qui a disparu passe à
  l'état resolue.
- geometries_corriger : écrit la géométrie corrigée sur place, pour la
  provenance interne seulement, et seulement si la géométrie n'a pas changé
  depuis la détection. Les données reçues se corrigent au rechargement
  (ogr2ogr -makevalid) : elles restent dans la table d'anomalies, qui sert de
  retour au producteur.
- geometries_annuler : remet la géométrie d'origine des lignes corrigées, si
  elle n'a pas changé depuis la correction.

La provenance vient d'un fichier YAML (voir lire_provenances). Une table non
classée est à l'état a_classer : détectée, jamais corrigée.
"""
from __future__ import annotations

import fnmatch
import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from .reorga import QUERIES_DIR as QUERIES_REORGA, Sql, _commentaire, _DUREE_RE, nom_lisible

QUERIES_DIR = QUERIES_REORGA.parent / "n1"
TABLE_ANOMALIES = "geometrie_anomalie"
PROVENANCES = ("interne", "externe")
LONGUEUR_NOM = 63  # NAMEDATALEN - 1 : PostgreSQL tronque au-delà, en octets

# Famille de géométrie pour ST_CollectionExtract : 1 points, 2 lignes, 3 polygones.
FAMILLES = {"POINT": 1, "MULTIPOINT": 1, "LINESTRING": 2, "MULTILINESTRING": 2, "POLYGON": 3, "MULTIPOLYGON": 3}


# --------------------------------------------------------------------------
# Données
# --------------------------------------------------------------------------

@dataclass
class ColonneGeom:
    schema: str
    table: str
    colonne: str
    type_geom: str            # type déclaré, en majuscules (GEOMETRY si générique)
    type_objet: str = "r"     # r table, p table partitionnée, m vue matérialisée
    index_spatial: bool = False
    cle: list[str] = field(default_factory=list)
    types_cle: list[str] = field(default_factory=list)

    @property
    def nom(self) -> str:
        return nom_lisible(self.schema, self.table)


@dataclass
class Catalogue:
    colonnes: list[ColonneGeom]
    noms: dict[str, set[str]] = field(default_factory=dict)        # schéma -> noms de relations pris
    # (schéma, nom de l'index GiST invalide) -> (table, première colonne)
    index_invalides: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    mots_cles: set[str] = field(default_factory=set)


@dataclass
class Provenances:
    """Motifs de schéma (eau_potable, reseaux*) ou de table (urbanisme.parcelles_bimby).
    Un motif de table l'emporte sur un motif de schéma."""
    interne: list[str] = field(default_factory=list)
    externe: list[str] = field(default_factory=list)

    def de(self, schema: str, table: str) -> str:
        for niveau_table in (True, False):
            trouvees = {
                prov for prov in PROVENANCES for motif in getattr(self, prov)
                if ("." in motif) == niveau_table
                and fnmatch.fnmatchcase(f"{schema}.{table}" if niveau_table else schema, motif)
            }
            if len(trouvees) > 1:
                raise ValueError(f"{nom_lisible(schema, table)} : interne et externe a la fois")
            if trouvees:
                return trouvees.pop()
        return "a_classer"


@dataclass
class Scripts:
    index_spatiaux: str = ""
    index_annuler: str = ""
    detecter: str = ""
    corriger: str = ""
    annuler: str = ""
    nb_index: int = 0
    nb_colonnes: int = 0
    nb_internes: int = 0
    avertissements: list[str] = field(default_factory=list)
    erreurs: list[str] = field(default_factory=list)


def lire_provenances(chemin: Path) -> Provenances:
    """Fichier YAML :

        interne: [eau_potable, assainissement, "reseaux*", urbanisme.parcelles_bimby]
        externe: [BDTOPO, TVB, "cadastre*"]
    """
    import yaml

    donnees = yaml.safe_load(Path(chemin).read_text(encoding="utf-8")) or {}
    if not isinstance(donnees, dict):
        raise ValueError(f"{chemin} : dictionnaire attendu (interne, externe)")
    inconnues = sorted(set(donnees) - set(PROVENANCES))
    if inconnues:
        raise ValueError(f"{chemin} : cle(s) inconnue(s) {', '.join(inconnues)}, attendu interne et externe")
    listes = {}
    for prov in PROVENANCES:
        valeur = donnees.get(prov) or []
        if not isinstance(valeur, list) or not all(isinstance(m, str) and m for m in valeur):
            raise ValueError(f"{chemin} : {prov} doit etre une liste de motifs")
        listes[prov] = valeur
    return Provenances(**listes)


def dans_perimetre(schema: str, table: str, inclure: list[str], exclure: list[str]) -> bool:
    """Motifs de schéma ou de table, comme pour les provenances."""
    def correspond(motif):
        return fnmatch.fnmatchcase(f"{schema}.{table}" if "." in motif else schema, motif)
    return (not inclure or any(correspond(m) for m in inclure)) and not any(correspond(m) for m in exclure)


def _tronquer(texte: str, octets: int) -> str:
    while len(texte.encode("utf-8")) > octets:
        texte = texte[:-1]
    return texte


def nom_index(table: str, colonne: str, pris: set[str], invalides: dict[str, tuple[str, str]]) -> str:
    """<table>_<colonne>_gist, raccourci avec une empreinte au-delà de 63 octets.
    Un nom pris par un index GiST invalide (création interrompue) sur la même table
    et la même colonne est réutilisé : le script le supprime avant de le recréer.
    Un index invalide sur une autre cible garde son nom, comme tout nom pris."""
    base = f"{table}_{colonne}"
    if len(f"{base}_gist".encode("utf-8")) > LONGUEUR_NOM:
        empreinte = hashlib.md5(base.encode("utf-8")).hexdigest()[:8]
        base = f"{_tronquer(base, LONGUEUR_NOM - len('_gist') - 9)}_{empreinte}"
    nom, i = f"{base}_gist", 2
    while nom in pris and invalides.get(nom) != (table, colonne):
        suffixe = f"_gist_{i}"
        nom, i = f"{_tronquer(base, LONGUEUR_NOM - len(suffixe))}{suffixe}", i + 1
    return nom


# --------------------------------------------------------------------------
# Expressions SQL
# --------------------------------------------------------------------------

def expr_corrigee(g: str, type_geom: str) -> str:
    """ST_MakeValid, ramenée à la famille et au caractère multiple de la colonne."""
    famille = FAMILLES.get(type_geom.removesuffix("M"))
    if famille is None:  # GEOMETRY, GEOMETRYCOLLECTION : le résultat tel quel
        return f"st_makevalid({g})"
    extraite = f"st_collectionextract(st_makevalid({g}), {famille})"
    return f"st_multi({extraite})" if type_geom.startswith("MULTI") else extraite


def expr_corrigeable(c: str, type_geom: str) -> str:
    """Géométrie corrigée non vide, valide, et du type de la colonne."""
    condition = f"{c} is not null and not st_isempty({c}) and st_isvalid({c})"
    if type_geom.removesuffix("M") in FAMILLES:
        condition += f" and geometrytype({c}) = {Sql.litteral(type_geom)}"
    return condition


def expr_ecart(o: str, c: str, type_geom: str) -> str:
    """Écart relatif de surface (polygones, géométrie générique) ou de longueur (lignes)."""
    famille = FAMILLES.get(type_geom.removesuffix("M"))
    if famille == 1:
        return "null::numeric"
    mesure = "st_length" if famille == 2 else "st_area"
    return (f"case when {mesure}({o}) > 0 then round((abs({mesure}({c}) - {mesure}({o})) / {mesure}({o}))::numeric, 4) end")


# --------------------------------------------------------------------------
# Génération
# --------------------------------------------------------------------------

def generer(cat: Catalogue, provenances: Provenances, schema_cfg: str = "reorga_cfg",
            inclure: list[str] | None = None, exclure: list[str] | None = None,
            entete: str = "", lock_timeout: str = "5s") -> Scripts:
    s = Scripts()
    if not _DUREE_RE.match(lock_timeout):
        s.erreurs.append(f"lock_timeout {lock_timeout!r} : attendu un nombre suivi de ms, s ou min")
        return s
    q = Sql(cat.mots_cles)
    colonnes = [c for c in cat.colonnes
                if c.schema != schema_cfg and dans_perimetre(c.schema, c.table, inclure or [], exclure or [])]
    try:
        provenance = {(c.schema, c.table): provenances.de(c.schema, c.table) for c in colonnes}
    except ValueError as exc:
        s.erreurs.append(str(exc))
        return s
    s.nb_colonnes = len(colonnes)
    en_tete = "".join(_commentaire(ligne) + "\n" for ligne in entete.splitlines())

    # Index spatiaux --------------------------------------------------------
    pris = {schema: set(noms) for schema, noms in cat.noms.items()}
    index, annuler_index = [], []
    for c in colonnes:
        if c.index_spatial:
            continue
        invalides = {nom: cible for (schema, nom), cible in cat.index_invalides.items() if schema == c.schema}
        nom = nom_index(c.table, c.colonne, pris.setdefault(c.schema, set()), invalides)
        pris[c.schema].add(nom)
        idx = q.rel(c.schema, nom)
        creation = f"create index concurrently if not exists {q.ident(nom)} on {q.rel(c.schema, c.table)} using gist ({q.ident(c.colonne)});"
        if c.type_objet == "p":
            s.avertissements.append(f"{c.nom}.{c.colonne} : table partitionnee, index spatial a creer sans "
                                    f"CONCURRENTLY (la table est bloquee en ecriture pendant la creation)")
            index.append(f"{_commentaire(f'{c.nom}.{c.colonne} : table partitionnee, a faire a part')}\n"
                         f"-- {creation.replace(' concurrently', '')}")
            continue
        bloc = [_commentaire(f"{c.nom}.{c.colonne}")]
        if nom in invalides:
            bloc.append(f"drop index concurrently if exists {idx};")
        bloc.append(creation)
        index.append("\n".join(bloc))
        annuler_index.append(f"drop index concurrently if exists {idx};")
        s.nb_index += 1

    controle_index = (
        "-- Index invalides (creation interrompue) : relancer la generation, qui supprime et recree\n"
        "-- ceux de ses index spatiaux. Les autres sont a voir un par un.\n"
        "select n.nspname as schema_nom, c.relname as index_invalide\n"
        "from pg_index x join pg_class c on c.oid = x.indexrelid join pg_namespace n on n.oid = c.relnamespace\n"
        "where not x.indisvalid;\n"
    )
    s.index_spatiaux = (
        en_tete
        + "-- Index spatiaux manquants. A passer avec psql, SANS -1 : CREATE INDEX CONCURRENTLY\n"
          "-- ne s'execute pas dans une transaction. La saisie continue pendant la creation.\n"
          f"-- {s.nb_index} index.\n"
          "--\n"
          "-- Plus de memoire pour cette session, si le serveur en a (la creation va plus vite) :\n"
          "-- set maintenance_work_mem = '1GB';\n\n"
        + f"set lock_timeout = {Sql.litteral(lock_timeout)};\n\n"
        + "\n\n".join(index) + ("\n\n" if index else "")
        + controle_index
    )
    s.index_annuler = (
        en_tete
        + "-- Suppression des index spatiaux crees par le script index_spatiaux. Psql sans -1.\n\n"
        + f"set lock_timeout = {Sql.litteral(lock_timeout)};\n\n"
        + "\n".join(annuler_index) + "\n"
    )

    # Géométries ------------------------------------------------------------
    anomalies = q.rel(schema_cfg, TABLE_ANOMALIES)
    lit = Sql.litteral

    def filtre(c: ColonneGeom, alias: str = "a") -> str:
        return (f"{alias}.schema_nom = {lit(c.schema)} and {alias}.table_nom = {lit(c.table)} "
                f"and {alias}.colonne = {lit(c.colonne)}")

    def jointure_cle(c: ColonneGeom) -> str:
        return " and ".join(f"t.{q.ident(k)} = (a.cle ->> {lit(k)})::{t}" for k, t in zip(c.cle, c.types_cle))

    detecter = [en_tete + DDL_ANOMALIES.format(schema=q.ident(schema_cfg), table=anomalies,
                                               nom_index=q.ident(f"{TABLE_ANOMALIES}_detectee"),
                                               lock_timeout=lit(lock_timeout))]
    corriger: dict[tuple[str, str], list[str]] = {}
    annuler: dict[tuple[str, str], list[str]] = {}
    for c in colonnes:
        prov = provenance[(c.schema, c.table)]
        g = f"t.{q.ident(c.colonne)}"
        if c.cle:
            cle = "jsonb_build_object(" + ", ".join(f"{lit(k)}, t.{q.ident(k)}" for k in c.cle) + ")"
            corrigeable = expr_corrigeable("i.geom_corrigee", c.type_geom)
        else:
            cle = "jsonb_build_object('ctid', t.ctid::text)"
            corrigeable = "false"
            if prov == "interne":
                s.avertissements.append(f"{c.nom}.{c.colonne} : table interne sans cle primaire, "
                                        f"anomalies notees sans correction")
        detecter.append(
            f"{_commentaire(f'{c.nom}.{c.colonne} ({prov})')}\n"
            f"with invalides as (\n"
            f"    select {cle} as cle, st_isvalidreason({g}) as raison, {g} as geom_origine,\n"
            f"           {expr_corrigee(g, c.type_geom)} as geom_corrigee\n"
            f"    from {q.rel(c.schema, c.table)} t\n"
            f"    where not st_isvalid({g})\n"
            f"), resolues as (\n"
            f"    update {anomalies} a set etat = 'resolue', resolue_le = now()\n"
            f"    where {filtre(c)} and a.etat = 'detectee'\n"
            f"      and not exists (select 1 from invalides i where i.cle = a.cle)\n"
            f")\n"
            f"insert into {anomalies} as a (schema_nom, table_nom, colonne, cle, provenance, raison,\n"
            f"                              geom_origine, geom_corrigee, corrigeable, ecart)\n"
            f"select {lit(c.schema)}, {lit(c.table)}, {lit(c.colonne)}, i.cle, {lit(prov)}, i.raison,\n"
            f"       i.geom_origine, i.geom_corrigee, coalesce({corrigeable}, false),\n"
            f"       {expr_ecart('i.geom_origine', 'i.geom_corrigee', c.type_geom)}\n"
            f"from invalides i\n"
            f"on conflict (schema_nom, table_nom, colonne, cle) where etat = 'detectee' do update\n"
            f"set provenance = excluded.provenance, raison = excluded.raison, geom_origine = excluded.geom_origine,\n"
            f"    geom_corrigee = excluded.geom_corrigee, corrigeable = excluded.corrigeable,\n"
            f"    refusee = a.refusee and st_asewkb(a.geom_origine) = st_asewkb(excluded.geom_origine),\n"
            f"    ecart = excluded.ecart, detectee_le = now();"
        )
        if not c.cle or c.type_objet == "m":
            continue
        cible = q.rel(c.schema, c.table)
        colonne = q.ident(c.colonne)
        annuler.setdefault((c.schema, c.table), []).append(
            f"{_commentaire(f'{c.nom}.{c.colonne}')}\n"
            f"with remises as (\n"
            f"    update {cible} t set {colonne} = a.geom_origine\n"
            f"    from {anomalies} a\n"
            f"    where {filtre(c)} and a.etat = 'corrigee'\n"
            f"      and {jointure_cle(c)}\n"
            f"      and st_asewkb({g}) = st_asewkb(a.geom_corrigee)\n"
            f"    returning a.id\n"
            f")\n"
            f"update {anomalies} a set etat = 'annulee', annulee_le = now() from remises r where a.id = r.id;"
        )
        if prov != "interne":
            continue
        s.nb_internes += 1
        corriger.setdefault((c.schema, c.table), []).append(
            f"{_commentaire(f'{c.nom}.{c.colonne}')}\n"
            f"with corrigees as (\n"
            f"    update {cible} t set {colonne} = a.geom_corrigee\n"
            f"    from {anomalies} a\n"
            f"    where {filtre(c)} and a.etat = 'detectee' and a.corrigeable and not a.refusee\n"
            f"      and a.provenance = 'interne'\n"
            f"      and {jointure_cle(c)}\n"
            f"      and st_asewkb({g}) = st_asewkb(a.geom_origine)\n"
            f"    returning a.id\n"
            f")\n"
            f"update {anomalies} a set etat = 'corrigee', corrigee_le = now() from corrigees c where a.id = c.id;"
        )

    def transactions(par_table: dict[tuple[str, str], list[str]]) -> list[str]:
        """Une transaction par table : toutes ses colonnes sont écrites, ou aucune.
        Une instruction par colonne, pour qu'une ligne invalide sur deux colonnes
        reçoive les deux mises à jour."""
        return [f"begin;\nset local lock_timeout = {lit(lock_timeout)};\n\n" + "\n\n".join(blocs) + "\n\ncommit;"
                for blocs in par_table.values()]

    detecter.append(
        "-- Bilan par provenance : anomalies a l'etat detectee.\n"
        f"select provenance, schema_nom, table_nom, colonne, count(*) as anomalies,\n"
        f"       count(*) filter (where corrigeable) as corrigeables,\n"
        f"       count(*) filter (where refusee) as refusees, max(ecart) as ecart_max\n"
        f"from {anomalies}\nwhere etat = 'detectee'\ngroup by 1, 2, 3, 4\norder by 1, 2, 3, 4;"
    )
    s.detecter = "\n\n".join(detecter) + "\n"
    bilan = (
        "-- Bilan : anomalies internes restantes (non corrigeables, refusees, ou geometrie modifiee depuis la detection).\n"
        f"select schema_nom, table_nom, colonne, etat, corrigeable, refusee, count(*) as lignes\n"
        f"from {anomalies}\nwhere provenance = 'interne' and etat in ('detectee', 'corrigee')\n"
        f"group by 1, 2, 3, 4, 5, 6\norder by 1, 2, 3, 4, 5, 6;\n"
    )
    corriger = transactions(corriger)
    s.corriger = (
        en_tete
        + "-- Correction sur place des geometries invalides de provenance interne. Une transaction par table.\n"
          "-- Seules les lignes corrigeables, non refusees, dont la geometrie n'a pas change depuis la\n"
          "-- detection sont ecrites. Les declencheurs de la table s'executent (date de mise a jour, par exemple).\n"
          "-- Avant : relire la table d'anomalies dans QGIS (geom_origine, geom_corrigee, ecart) et passer\n"
          "-- refusee a true pour une correction refusee.\n\n"
        + "\n\n".join(corriger) + ("\n\n" if corriger else "")
        + bilan
    )
    annuler = transactions(annuler)
    s.annuler = (
        en_tete
        + "-- Retour a la geometrie d'origine des lignes corrigees, si elles n'ont pas change depuis la correction.\n\n"
        + "\n\n".join(annuler) + ("\n\n" if annuler else "")
        + "-- Lignes corrigees non remises (modifiees depuis la correction) :\n"
        + f"select schema_nom, table_nom, colonne, count(*) as lignes from {anomalies}\n"
          "where etat = 'corrigee' group by 1, 2, 3 order by 1, 2, 3;\n"
    )
    return s


DDL_ANOMALIES = """\
-- Detection des geometries invalides. Ne modifie aucune table de donnees.
-- Se passe avec psql ou dans pgAdmin. Se rejoue.

-- ST_IsValid ecrit une NOTICE par geometrie invalide : la raison est dans la table d'anomalies.
set client_min_messages = warning;
-- Une table occupee au-dela de ce delai arrete le script. Les tables deja lues restent notees.
set lock_timeout = {lock_timeout};

create schema if not exists {schema};

create table if not exists {table} (
    id bigint generated always as identity primary key,
    schema_nom text not null,
    table_nom text not null,
    colonne text not null,
    cle jsonb not null,
    provenance text not null check (provenance in ('interne', 'externe', 'a_classer')),
    raison text,
    geom_origine geometry not null,
    geom_corrigee geometry,
    corrigeable boolean not null,
    refusee boolean not null default false,
    ecart numeric,
    etat text not null default 'detectee' check (etat in ('detectee', 'corrigee', 'annulee', 'resolue')),
    detectee_le timestamptz not null default now(),
    corrigee_le timestamptz,
    annulee_le timestamptz,
    resolue_le timestamptz
);
create unique index if not exists {nom_index} on {table} (schema_nom, table_nom, colonne, cle) where etat = 'detectee';

comment on table {table} is 'Geometries invalides : reperees, notees, corrigees dans une etape dediee (nettoyage N1)';
comment on column {table}.cle is 'Cle primaire de la ligne, ou ctid pour une table sans cle (pas de correction)';
comment on column {table}.provenance is 'interne : corrigee sur place ; externe : a corriger au rechargement ; a_classer : non corrigee';
comment on column {table}.geom_corrigee is 'ST_MakeValid ramenee au type de la colonne';
comment on column {table}.corrigeable is 'Correction non vide, valide, du type de la colonne (recalcule a chaque detection)';
comment on column {table}.refusee is 'A passer a true pour refuser une correction. Garde a la detection suivante tant que la geometrie d''origine ne change pas';
comment on column {table}.ecart is 'Ecart relatif de surface (polygones) ou de longueur (lignes) entre origine et correction';
comment on column {table}.etat is 'detectee, corrigee (sur place), annulee (origine remise), resolue (n''est plus invalide)';"""


# --------------------------------------------------------------------------
# Lecture en base
# --------------------------------------------------------------------------

def charger(conn) -> Catalogue:
    """Lit le catalogue. Lecture seule."""
    from psycopg.rows import dict_row

    cur = conn.cursor(row_factory=dict_row)
    colonnes = [
        ColonneGeom(r["schema_nom"], r["table_nom"], r["colonne"], r["type_geom"], r["type_objet"],
                    r["index_spatial"], list(r["cle"]), list(r["types_cle"]))
        for r in cur.execute((QUERIES_DIR / "geometries.sql").read_text(encoding="utf-8")).fetchall()
    ]
    noms: dict[str, set[str]] = {}
    invalides: dict[tuple[str, str], tuple[str, str]] = {}
    for r in cur.execute((QUERIES_DIR / "noms.sql").read_text(encoding="utf-8")).fetchall():
        noms.setdefault(r["schema_nom"], set()).add(r["nom"])
        if r["index_table"]:
            invalides[(r["schema_nom"], r["nom"])] = (r["index_table"], r["index_colonne"])
    mots_cles = {r["mot"] for r in cur.execute((QUERIES_REORGA / "mots_cles.sql").read_text(encoding="utf-8")).fetchall()}
    return Catalogue(colonnes, noms, invalides, mots_cles)
