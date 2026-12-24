from datetime import date
from types import SimpleNamespace

import pytest
from conftest import quote

from tracker.__main__ import run
from tracker.storage import load_quotes

CONFIG = """
searches:
  - name: Japon
    origins: [Barcelone, Marseille]
    destination: Japon
    depart_from: 2027-05-01
    depart_to: 2027-05-03
    stay_days: [10]
    alert_below: 700
"""


def source(name, prices=None, error=None):
    def collect(search, ctx):
        if error:
            raise RuntimeError(error)
        return [quote(p, ctx.run_date, origin=o, source=name, link="https://example.test/<x>")
                for p, o in zip(prices, ["BCN", "MRS"])], "ok"
    return SimpleNamespace(NAME=name, collect=collect)


@pytest.fixture
def setup(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG, encoding="utf-8")
    sources = [source("Panne", error="HTTP 503"), source("Fake", [680, 900])]
    kwargs = dict(sources=sources, data_file=tmp_path / "data" / "prices.csv", out_file=tmp_path / "out" / "email.html")
    return cfg, tmp_path, kwargs


def test_dry_run_writes_email_without_touching_history(setup):
    cfg, tmp, kw = setup
    html = run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), **kw)
    assert (tmp / "out" / "email.html").read_text(encoding="utf-8") == html
    assert not (tmp / "data").exists()
    assert "680 €" in html and "Alerte" in html
    assert "❌ Panne : HTTP 503" in html and "✅ Fake" in html
    assert "&lt;x&gt;" in html  # données externes échappées


def test_real_run_appends_history_and_requires_mail_secrets(setup):
    cfg, tmp, kw = setup
    with pytest.raises(SystemExit, match="GMAIL_USER"):
        run(cfg, dry_run=False, env={}, today=date(2027, 1, 10), **kw)
    saved = load_quotes(tmp / "data" / "prices.csv")
    assert sorted(q.price for q in saved) == [680, 900]

    with pytest.raises(SystemExit):
        run(cfg, dry_run=False, env={}, today=date(2027, 1, 11), **kw)
    assert len(load_quotes(tmp / "data" / "prices.csv")) == 4


def test_invalid_config_raises_value_error(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG.replace("Barcelone", "Madrid"), encoding="utf-8")
    with pytest.raises(ValueError, match="Madrid"):
        run(cfg, dry_run=True, env={}, data_file=tmp_path / "p.csv", out_file=tmp_path / "e.html")


def test_one_off_search_neither_reads_nor_writes_history(setup, monkeypatch):
    cfg, tmp, kw = setup
    sent = []
    monkeypatch.setattr("tracker.report.send_email", lambda html, subject, *a: sent.append(subject))
    env = {"GMAIL_USER": "u", "GMAIL_APP_PASSWORD": "p", "MAIL_TO": "a@x.fr"}
    run(cfg, dry_run=False, env=env, today=date(2027, 1, 10), keep_history=False, **kw)
    assert not (tmp / "data").exists()
    assert sent and "680" in sent[0]


def test_subject_shows_cheapest_search_and_email_counts_earlier_run_of_the_day(setup, monkeypatch):
    cfg, tmp, kw = setup
    cfg.write_text(CONFIG + "  - {name: Flexible, origins: [Barcelone, Marseille], destination: Japon, depart_from: 2027-05-01, depart_to: 2027-05-03, stay_days: [10]}\n", encoding="utf-8")
    sent = []
    monkeypatch.setattr("tracker.report.send_email", lambda html, subject, *a: sent.append((subject, html)))
    env = {"GMAIL_USER": "u", "GMAIL_APP_PASSWORD": "p", "MAIL_TO": "a@x.fr"}
    def offer(s, price, run_date, **kw):
        q = quote(price, run_date, source="S", **kw)
        q.search = s.name
        return [q], "ok"
    evening = SimpleNamespace(NAME="S", collect=lambda s, ctx: offer(s, 600 if s.name == "Flexible" else 1400, ctx.run_date))
    morning = SimpleNamespace(NAME="S", collect=lambda s, ctx: offer(s, 1300, ctx.run_date, origin="MRS"))
    run(cfg, dry_run=False, env=env, today=date(2027, 1, 10), send=False, **{**kw, "sources": [evening]})
    run(cfg, dry_run=False, env=env, today=date(2027, 1, 10), **{**kw, "sources": [morning]})
    subject, html = sent[0]
    assert "600 € (Flexible)" in subject  # la recherche la moins chère, relevé précédent du jour compris
    assert "Meilleur prix du jour : 1 300 €" in html  # 5-22 mai : 1 400 € du relevé précédent battu


def test_indicative_prices_are_stored_but_never_the_best(setup):
    cfg, tmp, kw = setup

    def collect(search, ctx):
        cache = quote(500, ctx.run_date, source="Cache")
        cache.kind = "indicatif"
        return [cache, quote(800, ctx.run_date, source="G", dep="2027-05-02")], "ok"
    kw["sources"] = [SimpleNamespace(NAME="Mix", collect=collect)]
    with pytest.raises(SystemExit):
        run(cfg, dry_run=False, env={}, today=date(2027, 1, 10), **kw)
    assert sorted(q.kind for q in load_quotes(tmp / "data" / "prices.csv")) == ["aller-retour", "indicatif"]
    html = run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), **kw)
    assert "800 €" in html and "500 €" not in html


def cache(prices):
    """Source au cache non vérifiable : que des prix indicatifs, un par date de retour."""
    def collect(search, ctx):
        quotes = [quote(p, ctx.run_date, source="Cache", ret=f"2027-05-{11 + i}", duration_min=895, link="https://example.test/<x>")
                  for i, p in enumerate(prices)]
        for q in quotes:
            q.kind = "indicatif"
        return quotes, "ok"
    return SimpleNamespace(NAME="Cache", collect=collect)


NO_ANALYSIS = ["ACHETER", "ATTENDRE", "SURVEILLER", "confiance", "Fenêtre d'achat", "Alerte", "Meilleur prix du jour",
               "Moyenne mobile", "Plus bas historique", "Percentile", "Évolution", "Villes de départ", "Par durée de séjour"]


def test_only_indicative_prices_gives_the_five_cheapest_without_any_advice(setup, monkeypatch):
    cfg, tmp, kw = setup
    cfg.write_text("google: {max_requests: 0}\n" + CONFIG, encoding="utf-8")
    sent = []
    monkeypatch.setattr("tracker.report.send_email", lambda html, subject, *a: sent.append((subject, html)))
    env = {"GMAIL_USER": "u", "GMAIL_APP_PASSWORD": "p", "MAIL_TO": "a@x.fr"}
    # veille avec un prix vérifié plus cher : ni comparaison ni « plus bas historique » pour autant
    run(cfg, dry_run=False, env=env, today=date(2027, 1, 9), send=False, **{**kw, "sources": [source("Fake", [990, 995])]})
    # 500 € est sous le seuil d'alerte (700 €) : pas d'alerte sur un prix non vérifié
    run(cfg, dry_run=False, env=env, today=date(2027, 1, 10), **{**kw, "sources": [cache([560, 500, 550, 510, 540, 520, 530])]})
    subject, html = sent[0]
    positions = [html.index(f"{p} €") for p in (500, 510, 520, 530, 540)]
    assert positions == sorted(positions)
    assert "550 €" not in html and "560 €" not in html
    assert html.count("indicatif, escales non vérifiées") == 5
    assert "Google n'est pas relevé ici" in html
    assert "14 h 55" not in html  # durée du cache : sans l'attente aux escales, donc trompeuse
    assert "&lt;x&gt;" in html and "<x>" not in html  # données externes échappées
    assert not [w for w in NO_ANALYSIS if w in html or w in subject]
    assert "🔔" not in subject and "€" not in subject
    assert len(load_quotes(tmp / "data" / "prices.csv")) == 9  # l'historique garde tous les prix


def test_indicative_email_keeps_other_searches_and_earlier_run_of_the_day(setup):
    cfg, tmp, kw = setup
    cfg.write_text(CONFIG + "  - {name: Autre, origins: [Barcelone], destination: Japon, depart_from: 2027-05-01, depart_to: 2027-05-01, stay_days: [10]}\n", encoding="utf-8")

    def collect(s, ctx):
        quotes, note = (cache([500]) if s.name == "Autre" else source("Fake", [680])).collect(s, ctx)
        for q in quotes:
            q.search = s.name
        return quotes, note
    kw["sources"] = [SimpleNamespace(NAME="S", collect=collect)]
    run(cfg, dry_run=False, env={}, today=date(2027, 1, 10), send=False, **kw)
    html = run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), **{**kw, "sources": [SimpleNamespace(NAME="S", collect=lambda s, c: ([], "ok"))]})
    assert "Meilleur prix du jour : 680 €" in html  # la recherche vérifiée garde son analyse
    assert "500 €" in html and html.count("indicatif, escales non vérifiées") == 1  # relevé précédent du jour
    # Google fait partie de ce relevé : l'e-mail ne prétend pas le contraire
    assert "Google n'est pas relevé ici" not in html and "aucun prix vérifié" in html


def test_paused_search_is_not_collected(setup):
    cfg, tmp, kw = setup
    cfg.write_text(CONFIG + "    paused: true\n  - {name: Autre, origins: [Marseille], destination: Japon, depart_from: 2027-05-01, depart_to: 2027-05-01, stay_days: [10]}\n", encoding="utf-8")
    seen = []
    kw["sources"] = [SimpleNamespace(NAME="S", collect=lambda s, ctx: (seen.append((s.name, ctx.google_budget)) or ([], "ok")))]
    run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), **kw)
    assert seen == [("Autre", 150)]

def test_unused_google_budget_goes_to_next_search(setup):
    cfg, tmp, kw = setup
    cfg.write_text("google: {max_requests: 200}\n" + CONFIG + "  - {name: Autre, origins: [Marseille], destination: Japon, depart_from: 2027-05-01, depart_to: 2027-05-01, stay_days: [10]}\n", encoding="utf-8")
    seen = []

    def collect(s, ctx):
        seen.append(ctx.google_budget)
        ctx.google_used += 40
        return [], "ok"
    kw["sources"] = [SimpleNamespace(NAME="S", collect=collect)]
    run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), **kw)
    assert seen == [100, 160]


def test_evening_run_stores_without_email_and_knows_morning_prices(setup):
    cfg, tmp, kw = setup
    seen = []
    spy = SimpleNamespace(NAME="Spy", collect=lambda s, ctx: (seen.append(len(ctx.done_today)), ([], "ok"))[1])
    with pytest.raises(SystemExit):
        run(cfg, dry_run=False, env={}, today=date(2027, 1, 10), **kw)
    run(cfg, dry_run=False, env={}, today=date(2027, 1, 10), send=False, **{**kw, "sources": kw["sources"] + [spy]})
    assert seen == [2]
    assert len(load_quotes(tmp / "data" / "prices.csv")) == 4


PAST = "  - {name: Passée, origins: [Barcelone], destination: Japon, depart_from: 2027-01-05, depart_to: 2027-01-10, stay_days: [10]}\n"


def spy(seen):
    return SimpleNamespace(NAME="S", collect=lambda s, ctx: (seen.append(s.name) or ([], "ok")))


def test_search_without_future_departure_is_skipped_with_info_log(setup, caplog):
    cfg, tmp, kw = setup
    cfg.write_text(CONFIG + PAST, encoding="utf-8")
    seen = []
    with caplog.at_level("INFO", logger="tracker"):
        html = run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), **{**kw, "sources": [spy(seen)]})  # départ le jour même : trop tard
    assert seen == ["Japon"] and "Passée" not in html
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [("INFO", "Passée : aucun départ futur, recherche sautée")]


@pytest.mark.parametrize("today, weekdays", [
    (date(2027, 5, 3), ""),  # dernier départ aujourd'hui
    (date(2027, 6, 1), ""),
    (date(2027, 5, 1), "    depart_weekdays: [samedi]\n"),  # il reste des jours, mais aucun samedi
])
def test_no_future_search_succeeds_without_email(setup, monkeypatch, caplog, today, weekdays):
    cfg, tmp, kw = setup
    cfg.write_text(CONFIG + weekdays, encoding="utf-8")
    sent, seen = [], []
    monkeypatch.setattr("tracker.report.send_email", lambda *a: sent.append(a))
    env = {"GMAIL_USER": "u", "GMAIL_APP_PASSWORD": "p", "MAIL_TO": "a@x.fr"}
    with caplog.at_level("INFO", logger="tracker"):
        assert run(cfg, dry_run=False, env=env, today=today, **{**kw, "sources": [spy(seen)]}) is None
    assert not sent and not seen
    assert not (tmp / "out").exists() and not (tmp / "data").exists()
    assert "Japon : aucun départ futur, recherche sautée" in caplog.text and "ni relevé ni e-mail" in caplog.text


def test_search_that_never_had_a_valid_return_still_fails(setup):
    cfg, tmp, kw = setup
    cfg.write_text(CONFIG.replace("stay_days: [10]", "return_date: 2027-04-01"), encoding="utf-8")
    seen = []
    run(cfg, dry_run=True, env={}, today=date(2027, 1, 10), **{**kw, "sources": [spy(seen)]})
    assert seen == ["Japon"]  # erreur de saisie, pas une recherche terminée : les sources la signalent
