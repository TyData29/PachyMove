from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import click

from . import reorga, reorga_proposition
from .collector import collect
from .connection import open_connection, resolve_password
from .log_analyzer import analyze_directory
from .reporter import generate_dashboard, generate_report, render_html, report_stem


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()] if value else []


@click.group()
def cli():
    """pgaudit-runner — Pré-audit PostgreSQL avant migration majeure."""
    # Certaines consoles Windows exposent un encodage stdout/stderr restreint
    # (ex. 'ascii'), sans rapport avec l'encodage réel du terminal — tout
    # message accentué (nos textes FR, ou un message PostgreSQL localisé,
    # cf. log_analyzer.py) y plante l'outil entier avec une UnicodeEncodeError
    # au lieu de simplement mal s'afficher. errors="replace" dégrade
    # proprement (un caractère devient �) plutôt que d'interrompre le run.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


@cli.command(name="collect")
@click.option("--host", default=None, help="Hôte PostgreSQL (obligatoire hors --dry-run)")
@click.option("--port", default=5432, show_default=True, type=int)
@click.option("--user", default=None, help="Utilisateur PostgreSQL (obligatoire hors --dry-run)")
@click.option("--dbnames", default="", help="Bases ciblées (séparées par virgule)")
@click.option(
    "--maintenance-db", default="postgres", show_default=True,
    help="Base de connexion pour les requêtes scope:instance",
)
@click.option(
    "--manifest", required=True, type=click.Path(exists=True, path_type=Path),
    help="Chemin d'un manifeste YAML, ou d'un dossier pour tous les lancer à la suite "
         "(ex. --manifest manifests/)",
)
@click.option(
    "--output", default=Path("output"), show_default=True, type=click.Path(path_type=Path),
    help="Dossier de sortie du JSON",
)
@click.option("--tags", default="", help="Filtrer par tags (virgule-séparés)")
@click.option("--only", default="", help="Exécuter uniquement ces ids (virgule-séparés)")
@click.option("--exclude", default="", help="Exclure ces ids (virgule-séparés)")
@click.option("--service", default=None, help="Nom de service pg_service.conf")
@click.option("--target-host", default=None, help="Hôte PostgreSQL cible")
@click.option("--target-port", default=None, type=int, help="Port cible")
@click.option("--target-user", default=None, help="Utilisateur cible")
@click.option("--target-service", default=None, help="Nom de service pg_service.conf cible")
@click.option("--target-maintenance-db", default=None, help="Base de connexion cible pour scope:instance")
@click.option("--target-dbnames", default=None, help="Bases ciblées côté cible (séparées par virgule)")
@click.option(
    "--migration-method", default=None,
    type=click.Choice(["pg_upgrade", "dump_restore"]),
    help="Force l'interprétation de la méthode de migration en cas d'ambiguïté (même serveur)",
)
@click.option(
    "--work-mem", default=None,
    help="SET work_mem en début de session (ex. 256MB) — utile pour les scans lourds "
         "(data_quality_on_tables) sur un serveur au réglage par défaut trop bas",
)
@click.option(
    "--quiet", is_flag=True,
    help="Supprime la progression en direct (utile en usage scripté)",
)
@click.option("--dry-run", is_flag=True, help="Simule sans connexion réelle")
@click.option(
    "--with-report/--no-with-report", default=True, show_default=True,
    help="Génère aussi le rapport Markdown juste après la collecte",
)
@click.option(
    "--max-rows", default=100, show_default=True,
    type=click.IntRange(min=1),
    help="Seuil de troncature des résultats (rapport auto, si --with-report)",
)
def collect_cmd(
    host: Optional[str],
    port: int,
    user: Optional[str],
    dbnames: str,
    maintenance_db: str,
    manifest: Path,
    output: Path,
    tags: str,
    only: str,
    exclude: str,
    service: Optional[str],
    target_host: Optional[str],
    target_port: Optional[int],
    target_user: Optional[str],
    target_service: Optional[str],
    target_maintenance_db: Optional[str],
    target_dbnames: Optional[str],
    migration_method: Optional[str],
    dry_run: bool,
    with_report: bool,
    max_rows: int,
    work_mem: Optional[str],
    quiet: bool,
) -> None:
    """Exécute les requêtes d'audit et produit un JSON horodaté."""
    if not dry_run and (not host or not user):
        raise click.UsageError(
            "--host et --user sont obligatoires hors --dry-run "
            "(ou ajoutez --dry-run pour valider le manifeste sans connexion réelle)."
        )
    host = host or "(dry-run)"
    user = user or "(dry-run)"

    manifests_dir = manifest if manifest.is_dir() else manifest.parent
    queries_dir = manifests_dir.parent / "queries"
    if not queries_dir.exists():
        raise click.ClickException(f"Dossier queries introuvable : {queries_dir}")

    manifest_paths = sorted(manifest.glob("*.yaml")) if manifest.is_dir() else [manifest]
    if not manifest_paths:
        raise click.ClickException(f"Aucun manifeste .yaml trouvé dans {manifest}")

    # Une cible n'existe que si au moins un --target-* a été passé explicitement
    # (tous par défaut None) — l'héritage ci-dessous ne doit jamais en créer une
    # qui n'a pas été demandée.
    target_defined = any(
        v is not None
        for v in (target_host, target_port, target_user, target_service,
                  target_maintenance_db, target_dbnames)
    )

    for i, manifest_path in enumerate(manifest_paths, start=1):
        if len(manifest_paths) > 1:
            click.echo(f"=== Manifeste {i}/{len(manifest_paths)} : {manifest_path.name} ===")
        try:
            output_file = collect(
                host=host,
                port=port,
                user=user,
                dbnames=_csv(dbnames),
                maintenance_db=maintenance_db,
                manifest_path=manifest_path,
                queries_dir=queries_dir,
                output_dir=output,
                tags=_csv(tags),
                only=_csv(only),
                exclude=_csv(exclude),
                dry_run=dry_run,
                service=service,
                target_host=(target_host or host) if target_defined else None,
                target_port=(target_port or port) if target_defined else None,
                target_user=(target_user or user) if target_defined else None,
                target_service=target_service,
                target_maintenance_db=(target_maintenance_db or maintenance_db) if target_defined else None,
                target_dbnames=(_csv(target_dbnames) if target_dbnames else _csv(dbnames)) if target_defined else None,
                migration_method=migration_method,
                work_mem=work_mem,
                quiet=quiet,
            )
            click.echo(f"Audit sauvegardé : {output_file}")

            if with_report:
                report_path = output_file.with_name(f"{report_stem(output_file)}.md")
                md = generate_report(output_file, max_rows=max_rows)
                report_path.write_text(md, encoding="utf-8")
                click.echo(f"Rapport généré : {report_path}")
        except Exception as exc:
            raise click.ClickException(str(exc)) from exc


@cli.command(name="report")
@click.option(
    "--input", "input_file", required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Fichier JSON d'audit en entrée",
)
@click.option(
    "--output", "output_file", required=True,
    type=click.Path(path_type=Path),
    help="Fichier Markdown en sortie",
)
@click.option(
    "--max-rows", default=100, show_default=True,
    help="Seuil de troncature des résultats",
)
def report_cmd(input_file: Path, output_file: Path, max_rows: int) -> None:
    """Génère le rapport Markdown depuis un JSON d'audit."""
    try:
        if output_file.is_dir():
            output_file = output_file / f"{report_stem(input_file)}.md"
        md = generate_report(input_file, max_rows=max_rows)
        output_file.write_text(md, encoding="utf-8")
        click.echo(f"Rapport généré : {output_file}")
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command(name="html")
@click.option(
    "--input", "input_file", required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Fichier Markdown en entrée (rapport, éventuellement édité à la main)",
)
@click.option(
    "--output", "output_file", required=True,
    type=click.Path(path_type=Path),
    help="Fichier HTML en sortie",
)
def html_cmd(input_file: Path, output_file: Path) -> None:
    """Convertit un rapport Markdown en HTML autonome (CSS intégrée, sans dépendance externe)."""
    try:
        if output_file.is_dir():
            output_file = output_file / f"{input_file.stem}.html"
        md = input_file.read_text(encoding="utf-8")
        html = render_html(md)
        output_file.write_text(html, encoding="utf-8")
        click.echo(f"HTML généré : {output_file}")
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command(name="dashboard")
@click.option(
    "--input-dir", "input_dir", required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Dossier contenant les JSON d'audit (audit_*.json, ex. output/)",
)
@click.option(
    "--output", "output_file", default=None, type=click.Path(path_type=Path),
    help="Fichier HTML en sortie (défaut : <input-dir>/index.html) — doit rester "
         "dans --input-dir, les liens vers les rapports sont relatifs",
)
@click.option(
    "--max-rows", default=100, show_default=True,
    help="Seuil de troncature des rapports HTML régénérés pour chaque run",
)
def dashboard_cmd(input_dir: Path, output_file: Optional[Path], max_rows: int) -> None:
    """Page HTML agrégeant bloquants/vigilance/erreurs de tous les runs d'un
    dossier, avec lien vers le rapport HTML complet de chacun (régénéré à
    chaque appel, pour rester à jour)."""
    try:
        json_paths = sorted(input_dir.glob("audit_*.json"))
        if not json_paths:
            raise click.ClickException(f"Aucun audit_*.json trouvé dans {input_dir}")

        for path in json_paths:
            data = json.loads(path.read_text(encoding="utf-8"))
            manifest_name = (data.get("metadata") or {}).get("manifest_name") or path.stem
            md = generate_report(path, max_rows=max_rows)
            stem = report_stem(path)
            (input_dir / f"{stem}.md").write_text(md, encoding="utf-8")
            html = render_html(md, title=manifest_name)
            (input_dir / f"{stem}.html").write_text(html, encoding="utf-8")

        dashboard_html = generate_dashboard(json_paths)
        out = output_file or (input_dir / "index.html")
        if not out.is_absolute():
            out = input_dir / out
        input_dir_resolved = input_dir.resolve()
        out_resolved = out.resolve()
        if input_dir_resolved not in out_resolved.parents:
            raise click.ClickException("--output doit rester dans --input-dir (liens relatifs vers les rapports).")
        out_resolved.write_text(dashboard_html, encoding="utf-8")
        click.echo(f"Tableau de bord généré : {out_resolved}")
    except click.ClickException:
        raise
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command(name="reorga-sql")
@click.option("--host", default=None, help="Hôte PostgreSQL")
@click.option("--port", default=None, type=int, help="Port PostgreSQL (défaut : celui du service, sinon 5432)")
@click.option("--user", default=None, help="Utilisateur PostgreSQL")
@click.option("--service", default=None, help="Nom de service pg_service.conf")
@click.option("--dbname", required=True, help="Base à réorganiser")
@click.option("--schema", "schema_cfg", default="reorga_cfg", show_default=True,
              help="Schéma des tables de correspondance")
@click.option("--lot", "lots", multiple=True, help="Limiter aux relations de ce lot (répétable)")
@click.option("--lock-timeout", default="5s", show_default=True,
              help="Attente maximale d'un verrou avant l'arrêt du script (ms, s ou min)")
@click.option(
    "--output-dir", "output_dir", default="output", show_default=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Dossier des scripts générés",
)
def reorga_sql_cmd(host, port, user, service, dbname, schema_cfg, lots, lock_timeout, output_dir: Path) -> None:
    """Génère les scripts SQL d'une réorganisation depuis les tables de correspondance.

    Lit la correspondance et le catalogue, sans rien modifier. Écrit trois
    fichiers : appliquer (schémas créés avec les droits de leur schéma
    d'origine, renommages, déplacements, commentaires, vues de transition aux
    anciens noms), annuler (l'inverse) et fin_transition (suppression des vues
    de transition). Les relations gardent leurs droits. Les scripts sont à
    relire puis à passer avec psql.
    """
    try:
        password = resolve_password(host, port, user, dbname, service=service)
        with open_connection(host, port, user, dbname, service=service, password=password) as conn:
            renommages, catalogue = reorga.charger(conn, schema_cfg)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    entete = (
        f"Reorganisation de la base {dbname}, generee le {datetime.now():%d/%m/%Y %H:%M} "
        f"par pgaudit-runner reorga-sql\n"
        f"Correspondance : schema {schema_cfg}, lot(s) : {', '.join(lots) if lots else 'tous'}"
    )
    scripts = reorga.generer(renommages, catalogue, list(lots) or None, entete, schema_cfg,
                             lock_timeout=lock_timeout)

    if scripts.erreurs:
        click.echo("Correspondance incohérente avec la base, aucun script écrit :", err=True)
        for e in scripts.erreurs:
            click.echo(f"  - {e}", err=True)
        raise SystemExit(2)

    output_dir.mkdir(parents=True, exist_ok=True)
    # Un nom de base peut contenir / ou \ : le fichier reste dans output_dir.
    base_fichier = re.sub(r"[^\w-]", "_", dbname)
    for nom, contenu in (("appliquer", scripts.appliquer), ("annuler", scripts.annuler),
                         ("fin_transition", scripts.fin_transition)):
        chemin = output_dir / f"reorga_{base_fichier}_{ts}_{nom}.sql"
        chemin.write_text(contenu, encoding="utf-8")
        click.echo(f"Écrit : {chemin}")
    click.echo(
        f"{scripts.nb_relations} relation(s), {scripts.nb_colonnes} colonne(s) renommée(s), "
        f"{scripts.nb_vues} vue(s) de transition."
    )
    if scripts.avertissements:
        click.echo(f"{len(scripts.avertissements)} point(s) à relire (en tête du script appliquer) :")
        for a in scripts.avertissements:
            click.echo(f"  - {a}")


@cli.command(name="n1-sql")
@click.option("--host", default=None, help="Hôte PostgreSQL")
@click.option("--port", default=None, type=int, help="Port PostgreSQL (défaut : celui du service, sinon 5432)")
@click.option("--user", default=None, help="Utilisateur PostgreSQL")
@click.option("--service", default=None, help="Nom de service pg_service.conf")
@click.option("--dbname", required=True, help="Base à corriger")
@click.option("--schema", "schema_cfg", default="reorga_cfg", show_default=True,
              help="Schéma de la table d'anomalies (geometrie_anomalie)")
@click.option("--provenance", "fichier_provenance", default=None,
              type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Fichier YAML des provenances (interne, externe). Sans lui, rien n'est corrigé")
@click.option("--inclure", multiple=True, help="Motif de schéma ou de schéma.table à traiter (répétable, défaut : tout)")
@click.option("--exclure", multiple=True, help="Motif de schéma ou de schéma.table à laisser (répétable)")
@click.option("--lock-timeout", default="5s", show_default=True,
              help="Attente maximale d'un verrou avant l'arrêt du script (ms, s ou min)")
@click.option(
    "--output-dir", "output_dir", default="output", show_default=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Dossier des scripts générés",
)
def n1_sql_cmd(host, port, user, service, dbname, schema_cfg, fichier_provenance, inclure, exclure,
               lock_timeout, output_dir: Path) -> None:
    """Génère les scripts des corrections N1 : index spatiaux et géométries invalides.

    Lit le catalogue, sans rien modifier. Écrit cinq fichiers : index_spatiaux
    (CREATE INDEX CONCURRENTLY, psql sans -1) et index_spatiaux_annuler ;
    geometries_detecter (table d'anomalies, aucune donnée modifiée),
    geometries_corriger (sur place, provenance interne seulement) et
    geometries_annuler. Les scripts sont à relire puis à passer avec psql.
    """
    from . import n1

    try:
        provenances = n1.lire_provenances(fichier_provenance) if fichier_provenance else n1.Provenances()
        password = resolve_password(host, port, user, dbname, service=service)
        with open_connection(host, port, user, dbname, service=service, password=password) as conn:
            catalogue = n1.charger(conn)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    entete = (
        f"Corrections N1 de la base {dbname}, generees le {datetime.now():%d/%m/%Y %H:%M} par pgaudit-runner n1-sql\n"
        f"Table d'anomalies : {schema_cfg}.{n1.TABLE_ANOMALIES} ; provenances : "
        f"{fichier_provenance.name if fichier_provenance else 'aucune (rien a corriger)'}"
        + (f"\nInclus : {', '.join(inclure)}" if inclure else "")
        + (f"\nExclus : {', '.join(exclure)}" if exclure else "")
    )
    scripts = n1.generer(catalogue, provenances, schema_cfg, list(inclure), list(exclure), entete, lock_timeout)
    if scripts.erreurs:
        click.echo("Aucun script écrit :", err=True)
        for e in scripts.erreurs:
            click.echo(f"  - {e}", err=True)
        raise SystemExit(2)

    output_dir.mkdir(parents=True, exist_ok=True)
    base_fichier = re.sub(r"[^\w-]", "_", dbname)
    for nom, contenu in (("index_spatiaux", scripts.index_spatiaux), ("index_spatiaux_annuler", scripts.index_annuler),
                         ("geometries_detecter", scripts.detecter), ("geometries_corriger", scripts.corriger),
                         ("geometries_annuler", scripts.annuler)):
        chemin = output_dir / f"n1_{base_fichier}_{ts}_{nom}.sql"
        chemin.write_text(contenu, encoding="utf-8")
        click.echo(f"Écrit : {chemin}")
    click.echo(
        f"{scripts.nb_colonnes} colonne(s) géométrique(s), {scripts.nb_index} index spatial(aux) à créer, "
        f"{scripts.nb_internes} colonne(s) de provenance interne à corriger."
    )
    if scripts.avertissements:
        click.echo(f"{len(scripts.avertissements)} point(s) à relire :")
        for a in scripts.avertissements:
            click.echo(f"  - {a}")


def _source(valeur: str) -> tuple[str, str | None]:
    actuel, _, arrivee = valeur.partition("=")
    if not actuel:
        raise click.BadParameter(f"{valeur!r} : attendu schema ou schema=schema_arrivee")
    return actuel, arrivee or None


@cli.command(name="reorga-proposer")
@click.option("--host", default=None, help="Hôte PostgreSQL")
@click.option("--port", default=None, type=int, help="Port PostgreSQL (défaut : celui du service, sinon 5432)")
@click.option("--user", default=None, help="Utilisateur PostgreSQL")
@click.option("--service", default=None, help="Nom de service pg_service.conf")
@click.option("--dbname", required=True, help="Base à réorganiser")
@click.option("--schema", "schema_cfg", default="reorga_cfg", show_default=True,
              help="Schéma des tables de correspondance")
@click.option("--source", "sources", multiple=True,
              help="Schéma actuel, ou schéma=schéma_arrivée (répétable). "
                   "Sans arrivée : le nom du schéma normalisé")
@click.option("--regles", default=None, type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Fichier YAML des règles de nommage (thème, étape, forme du nom), à la place de --source")
@click.option("--lot", default=None, help="Lot des lignes ajoutées (défaut : celui des règles, sinon le schéma d'arrivée)")
@click.option(
    "--output-dir", "output_dir", default="output", show_default=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Dossier du script généré",
)
def reorga_proposer_cmd(host, port, user, service, dbname, schema_cfg, sources, regles, lot,
                        output_dir: Path) -> None:
    """Propose la correspondance des relations de quelques schémas.

    Écrit un script SQL qui ajoute aux tables de correspondance une ligne par
    relation des schémas --source (nom normalisé selon la charte, schéma
    d'arrivée donné) et une ligne par colonne à renommer. Avec --regles, les
    schémas, leurs arrivées et les exceptions par table viennent d'un fichier
    YAML. Les relations déjà présentes ne sont pas reprises. N'exécute rien :
    le script est à relire puis à passer avec psql.
    """
    if bool(sources) == bool(regles):
        raise click.ClickException("donner --source (une ou plusieurs fois) ou --regles, pas les deux")
    try:
        if regles:
            couples, lot_regles = reorga_proposition.lire_regles(regles)
            lot = lot or lot_regles
        else:
            couples = [reorga_proposition.Source(*_source(s)) for s in sources]
    except (click.BadParameter, ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    except Exception as exc:  # YAML mal formé
        raise click.ClickException(f"{regles} : {exc}") from exc
    try:
        password = resolve_password(host, port, user, dbname, service=service)
        with open_connection(host, port, user, dbname, service=service, password=password) as conn:
            relations, existantes, destinations, mots_cles = reorga_proposition.charger(conn, schema_cfg)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc

    prop = reorga_proposition.proposer(couples, relations, existantes, destinations, lot)
    for i in prop.inutilisees:
        click.echo(f"Attention : {i}", err=True)
    if prop.erreurs:
        click.echo("Aucun script écrit :", err=True)
        for e in prop.erreurs:
            click.echo(f"  - {e}", err=True)
        raise SystemExit(2)
    if not prop.relations:
        click.echo(f"Rien à proposer : {len(prop.deja)} relation(s) déjà dans la correspondance, "
                   f"{len(prop.ignorees)} partition(s) non reprise(s).")
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    entete = (
        f"Proposition de correspondance pour la base {dbname}, generee le {datetime.now():%d/%m/%Y %H:%M} "
        f"par pgaudit-runner reorga-proposer\n"
        f"Schemas : {', '.join(f'{c.schema} -> {c.arrivee or reorga_proposition.normaliser(c.schema)}' for c in couples)}"
        + (f"\nRegles : {regles.name}" if regles else "")
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    base_fichier = re.sub(r"[^\w-]", "_", dbname)
    chemin = output_dir / f"proposition_{base_fichier}_{ts}.sql"
    chemin.write_text(reorga_proposition.script(prop, schema_cfg, mots_cles, entete), encoding="utf-8")
    click.echo(f"Écrit : {chemin}")
    a_voir = sum(1 for p in prop.relations if p.remarques)
    click.echo(f"{len(prop.relations)} relation(s) proposée(s), dont {a_voir} avec une remarque, "
               f"{prop.nb_colonnes} colonne(s) à renommer.")
    if prop.deja:
        click.echo(f"{len(prop.deja)} relation(s) déjà dans la correspondance, non reprise(s).")
    if prop.ignorees:
        click.echo(f"{len(prop.ignorees)} partition(s) non reprise(s).")


@cli.command(name="analyze-logs")
@click.option(
    "--input-dir", "input_dir", required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Dossier contenant les fichiers de log PostgreSQL (log_connections)",
)
@click.option(
    "--pattern", default="*", show_default=True,
    help="Filtre de nom de fichier dans --input-dir (non récursif)",
)
@click.option(
    "--output", "output_file", default=None, type=click.Path(path_type=Path),
    help="Fichier JSON en sortie (défaut : output/connexions_<horodatage>.json)",
)
def analyze_logs_cmd(input_dir: Path, pattern: str, output_file: Optional[Path]) -> None:
    """Synthétise les connexions par rôle depuis des logs PostgreSQL (log_connections).

    Ne couvre ni la durée de session (nécessite log_disconnections) ni le détail
    des actions/tables (nécessite log_statement ou pgaudit) — ces réglages ne
    sont pas activés à la source. Sortie indexée par rôle, croisable avec
    role_membership_tree de rights_audit.json.
    """
    try:
        result = analyze_directory(input_dir, pattern=pattern)

        if output_file is None:
            ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
            output_file = Path("output") / f"connexions_{ts}.json"
        output_file.parent.mkdir(parents=True, exist_ok=True)

        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        meta = result["metadata"]
        click.echo(f"Synthèse générée : {output_file}")
        click.echo(
            f"{meta['connections_total']} connexion(s) sur {len(meta['files_processed'])} "
            f"fichier(s), {meta['lines_unparsed']} ligne(s) non reconnue(s)."
        )
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
