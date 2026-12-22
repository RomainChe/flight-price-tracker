"""Contrat de l'onglet Logs de Jarvis : les pannes sont journalisées, toutes les sources en panne font échouer le run."""
import logging
from datetime import date
from types import SimpleNamespace

import pytest

from tracker import __main__ as cli
from tracker.__main__ import AllSourcesDown, Incomplete, run
from tracker.models import Bilan
from tracker.storage import load_quotes
from conftest import quote
from test_main import CONFIG, source


def test_source_en_panne_journalisee_en_error(tmp_path, caplog):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    kw = dict(data_file=tmp_path / "data" / "prices.csv", out_file=tmp_path / "e.html")
    with caplog.at_level(logging.WARNING, "tracker"):
        run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), sources=[source("Panne", error="HTTP 503"), source("Fake", [680, 900])], **kw)
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [("ERROR", "Panne en échec : HTTP 503")]


def test_toutes_les_sources_en_panne_font_echouer_le_run_apres_l_email(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    out = tmp_path / "e.html"
    with pytest.raises(AllSourcesDown):
        run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), sources=[source("A", error="x"), source("B", error="y")],
            data_file=tmp_path / "data" / "prices.csv", out_file=out)
    assert "❌ A : x" in out.read_text(encoding="utf-8")  # l'e-mail montre quand même l'état des sources


def test_main_sort_en_code_1(monkeypatch):
    monkeypatch.setattr("sys.argv", ["tracker"])
    monkeypatch.setattr(cli, "run", lambda *a, **k: (_ for _ in ()).throw(AllSourcesDown("toutes")))
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1
    monkeypatch.setattr(cli, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("disque")))
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1
    monkeypatch.setattr(cli, "run", lambda *a, **k: (_ for _ in ()).throw(Incomplete("relevé incomplet")))
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 3  # Jarvis relance une fois sur ce code


def google(bilan, prices=(), error=None):
    def collect(search, ctx):
        ctx.bilan = bilan
        if error:
            raise RuntimeError(error)
        return [quote(p, ctx.run_date, source="Google Flights") for p in prices], str(bilan)
    return SimpleNamespace(NAME="Google Flights", collect=collect)


def test_releve_incomplet_garde_le_meilleur_prix_et_la_courbe(tmp_path, caplog):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    kw = dict(dry_run=False, env={}, send=False, data_file=tmp_path / "vols.csv", out_file=tmp_path / "e.html")
    run(cfg, today=date(2027, 1, 9), sources=[google(Bilan(250, 250, 20), [758])], **kw)
    coupe = google(Bilan(250, 120, 0, arret=True), [500])
    with caplog.at_level(logging.INFO, "tracker"), pytest.raises(Incomplete, match="Google Flights"):
        run(cfg, today=date(2027, 1, 10), sources=[coupe], **kw)
    assert "bilan Google Flights : 120/250 requêtes réussies, 0 retour(s) vérifié(s), arrêt après 5 échecs consécutifs" in caplog.messages
    assert "❌ Google Flights : relevé incomplet" in (tmp_path / "e.html").read_text(encoding="utf-8")
    # stocké en indicatif : calendrier seulement, ni meilleur prix ni courbe (Jarvis et trip-planner compris)
    assert [(q.price, q.kind) for q in load_quotes(tmp_path / "vols.csv")] == [(758, "aller-retour"), (500, "indicatif")]
    html = run(cfg, today=date(2027, 1, 11), sources=[google(Bilan(250, 250, 20), [700])], **kw)
    assert "Plus bas historique : 700 € (précédent : 758 €)" in html
    with pytest.raises(Incomplete):  # relevé du soir coupé : le prix vérifié du matin reste le meilleur du jour
        run(cfg, today=date(2027, 1, 11), sources=[coupe], **kw)
    assert "Meilleur prix du jour : 700 €" in (tmp_path / "e.html").read_text(encoding="utf-8")


def test_google_bloque_des_le_debut_est_incomplet_meme_si_une_autre_source_repond(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    kw = dict(dry_run=True, env={}, today=date(2027, 1, 10), data_file=tmp_path / "p.csv", out_file=tmp_path / "e.html")
    bloque = google(Bilan(250, 0, 0, arret=True), error="0/250 requêtes réussies")
    for autres in ([source("Fake", [680, 900])], []):
        with pytest.raises(Incomplete, match="Google Flights"):
            run(cfg, sources=[bloque, *autres], **kw)


def test_google_coupe_quand_max_requests_vaut_0(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("google: {max_requests: 0}\n" + CONFIG, encoding="utf-8")
    called = []
    google = SimpleNamespace(NAME="Google Flights", collect=lambda s, ctx: called.append(1) or ([], "ok"))
    run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), sources=[google, source("Fake", [680, 900])],
        data_file=tmp_path / "p.csv", out_file=tmp_path / "e.html")
    assert not called


def test_option_data_ecrit_l_historique_hors_du_depot(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    csv = tmp_path / "ailleurs" / "vols.csv"
    real_run = cli.run
    monkeypatch.setattr(cli, "run", lambda *a, **k: real_run(*a, **k, today=date(2027, 1, 10), sources=[source("Fake", [680, 900])],
                                                             out_file=tmp_path / "e.html"))
    monkeypatch.setattr("sys.argv", ["tracker", "--config", str(cfg), "--data", str(csv), "--no-email"])
    cli.main()
    assert csv.read_text(encoding="utf-8").count("\n") == 3  # en-tête + 2 prix
