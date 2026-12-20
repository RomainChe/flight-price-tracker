"""Point d'entrée : python -m tracker [--dry-run] [--no-email] [--config config.yaml] [--data prices.csv]"""
import argparse
import logging
import os
import sys
from datetime import date
from pathlib import Path

from . import analysis, expert, report, storage
from .config import load_config
from .models import INDICATIVE, Context, SourceBlocked, keep_cheapest
from .sources import SOURCES, google_flights

ROOT = Path(__file__).resolve().parents[1]
log = logging.getLogger("tracker")


class RunFailed(RuntimeError):
    """Le run doit échouer (code 1) : l'onglet Logs de Jarvis ne lit que son issue."""


class AllSourcesDown(RunFailed):
    """Aucune source n'a répondu."""


def run(config_path, dry_run: bool, env=os.environ, today: date | None = None, sources=SOURCES,
        data_file: Path = ROOT / "data" / "prices.csv", out_file: Path = ROOT / "out" / "email.html",
        keep_history: bool = True, send: bool = True):
    """keep_history=False : recherche ponctuelle, l'historique n'est ni lu ni modifié.
    send=False : relevé du soir, historique complété sans e-mail."""
    cfg = load_config(config_path)
    store = keep_history and not dry_run
    run_date = (today or date.today()).isoformat()
    quotes_path = data_file
    history = storage.load_quotes(quotes_path) if keep_history else []
    token = env.get("TRAVELPAYOUTS_TOKEN", "")
    searches = cfg.active
    remaining = cfg.google_max_requests  # ponytail: le reste ne passe qu'aux recherches suivantes (mettre la plus petite en premier)
    several = len(searches) > 1
    if not cfg.google_max_requests:  # Google coupé (GitHub Actions : ses IP sont bloquées)
        sources = [s for s in sources if s.NAME != google_flights.NAME]

    sections, statuses, subject = [], [], cfg.email_subject
    top = None  # (meilleure offre, conseil, recherche) toutes recherches confondues : objet de l'e-mail
    alert = False
    sources_ok = []  # une entrée par source et par recherche : toutes fausses = run en échec
    blocked = []  # sources qui répondent trop peu (Google bloqué) : run en échec
    for i, search in enumerate(searches):
        budget = max(1, remaining // (len(searches) - i))
        mine = [q for q in history if q.search == search.name and q.run_date < run_date]
        earlier = [q for q in history if q.search == search.name and q.run_date == run_date]
        ctx = Context(run_date, previous=mine + earlier, done_today=earlier,
                      google_budget=budget, google_pause=cfg.google_pause_seconds, token=token)
        for source in sources:
            label = f"{source.NAME} ({search.name})" if several else source.NAME
            try:
                quotes, note = source.collect(search, ctx)
                statuses.append((label, True, f"{len(quotes)} prix · {note}"))
                if "dernière erreur" in note:
                    log.warning("%s : %s", label, note)
                sources_ok.append(True)
            except Exception as e:  # une source en panne n'arrête pas les autres
                log.error("%s en échec : %s", label, e, exc_info=True)
                quotes = []
                statuses.append((label, False, str(e)))
                sources_ok.append(False)
                if isinstance(e, SourceBlocked):
                    blocked.append(label)
            ctx.quotes_so_far += quotes
        remaining -= ctx.google_used
        stored = keep_cheapest(ctx.quotes_so_far)
        # relevé précédent du même jour compris (comme l'onglet Voyages de Jarvis), le plus récent l'emporte
        fresh = {(q.source, q.combo) for q in stored}
        today_quotes = [q for q in stored + [q for q in earlier if (q.source, q.combo) not in fresh]
                        if q.kind != INDICATIVE]  # prix indicatifs : calendrier seulement

        if store:
            storage.append_quotes(quotes_path, stored)
        a = analysis.analyze(search, today_quotes, mine + today_quotes, run_date)
        advice = expert.recommend(search, a, date.fromisoformat(run_date))
        sections.append(report.section(search, a, advice))
        alert = alert or bool(a.get("alerts"))
        if a["best"] and (top is None or a["best"].price < top[0].price):
            top = (a["best"], advice, search)

    if top:
        best, advice, search = top
        subject += f" : {best.price:.0f} €{f' ({search.name})' if several else ''} · {advice['decision']}"
    if alert:
        subject = "🔔 " + subject

    html = report.build_email(run_date, sections, statuses)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(html, encoding="utf-8")
    deliver(html, subject, out_file, dry_run, send, env)  # e-mail d'abord : il montre l'état des sources
    if sources_ok and not any(sources_ok):
        raise AllSourcesDown("toutes les sources de prix sont en échec")
    if blocked:
        raise RunFailed(f"trop peu de requêtes réussies : {', '.join(blocked)}")
    return html


def deliver(html, subject, out_file, dry_run, send, env):
    if dry_run:
        print(f"Dry-run : e-mail généré dans {out_file} (non envoyé, historique non modifié).")
        return
    if not send:
        print("Historique complété, e-mail non envoyé (--no-email).")
        return

    user, password, to = env.get("GMAIL_USER"), env.get("GMAIL_APP_PASSWORD"), env.get("MAIL_TO", "")
    recipients = [r.strip() for r in to.split(",") if r.strip()]
    if not (user and password and recipients):
        sys.exit("Secrets GMAIL_USER, GMAIL_APP_PASSWORD et MAIL_TO requis pour envoyer l'e-mail (ou --dry-run).")
    report.send_email(html, subject, user, password, recipients)
    print(f"E-mail envoyé à {len(recipients)} destinataire(s).")


def main():
    parser = argparse.ArgumentParser(description="Suivi quotidien des prix de billets d'avion.")
    parser.add_argument("--config", default=ROOT / "config.yaml", type=Path)
    parser.add_argument("--data", default=ROOT / "data" / "prices.csv", type=Path,
                        help="historique CSV (relevé local : un fichier hors du dépôt)")
    parser.add_argument("--dry-run", action="store_true", help="génère out/email.html sans l'envoyer ni toucher à l'historique")
    parser.add_argument("--no-email", action="store_true", help="complète l'historique sans envoyer l'e-mail (relevé du soir)")
    args = parser.parse_args()
    # Journal sur stderr (log du run GitHub Actions), au format du contrat de l'onglet Logs de Jarvis.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # primp note en WARNING chaque connexion HTTP/2 que Google ferme (~100 requêtes) ; la requête suivante en ouvre une
    # autre (250/250 réussies le 2026-12-20). Une requête ratée reste journalisée par la source (WARNING google …).
    for handler in logging.root.handlers:
        handler.addFilter(lambda r: not r.getMessage().startswith("h2 connection driver error"))
    try:
        run(args.config, args.dry_run, send=not args.no_email, data_file=args.data)
    except RunFailed as e:
        log.error("%s : run en échec", e)
        sys.exit(1)
    except ValueError as e:  # erreur de configuration : message clair, sans trace
        log.error("configuration invalide : %s", e)
        sys.exit(f"Configuration invalide : {e}")
    except Exception:  # OSError sur le CSV, réponse inattendue : trace horodatée, run en échec
        log.exception("échec du relevé")
        sys.exit(1)


if __name__ == "__main__":
    main()
