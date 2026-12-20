"""Contrat de l'onglet Logs de Jarvis : les pannes sont journalisées, toutes les sources en panne font échouer le run."""
import logging
from datetime import date
from types import SimpleNamespace

import pytest

from tracker import __main__ as cli
from tracker.__main__ import AllSourcesDown, RunFailed, run
from tracker.models import SourceBlocked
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


def test_google_bloque_fait_echouer_le_run_meme_si_une_autre_source_repond(tmp_path, caplog):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    google = SimpleNamespace(NAME="Google Flights", collect=lambda s, ctx: (_ for _ in ()).throw(SourceBlocked("1/241 requêtes réussies")))
    with caplog.at_level(logging.ERROR, "tracker"), pytest.raises(RunFailed, match="Google Flights"):
        run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), sources=[google, source("Fake", [680, 900])],
            data_file=tmp_path / "p.csv", out_file=tmp_path / "e.html")
    assert ("ERROR", "Google Flights en échec : 1/241 requêtes réussies") in [(r.levelname, r.getMessage()) for r in caplog.records]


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
