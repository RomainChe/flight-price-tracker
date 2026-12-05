"""Contrat de l'onglet Logs de Jarvis : les pannes sont journalisées, toutes les sources en panne font échouer le run."""
import logging
from datetime import date
from types import SimpleNamespace

import pytest

from tracker import __main__ as cli
from tracker.__main__ import AllSourcesDown, run
from test_main import CONFIG, source


def test_source_en_panne_journalisee_en_error(tmp_path, caplog):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    kw = dict(data_dir=tmp_path / "data", out_file=tmp_path / "e.html", fetch_baseline=lambda s, t: [])
    with caplog.at_level(logging.WARNING, "tracker"):
        run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), sources=[source("Panne", error="HTTP 503"), source("Fake", [680, 900])], **kw)
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [("ERROR", "Panne en échec : HTTP 503")]


def test_toutes_les_sources_en_panne_font_echouer_le_run_apres_l_email(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    out = tmp_path / "e.html"
    with pytest.raises(AllSourcesDown):
        run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), sources=[source("A", error="x"), source("B", error="y")],
            data_dir=tmp_path / "data", out_file=out, fetch_baseline=lambda s, t: [])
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
