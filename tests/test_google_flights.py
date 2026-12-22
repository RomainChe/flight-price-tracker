import base64
import json
from types import SimpleNamespace
from datetime import date

import pytest
from conftest import quote
from fast_flights.pb.flights_pb2 import Info

from tracker.models import Bilan, Context
from tracker.sources import google_flights as g

TODAY = date(2027, 1, 10)


def page(items_best, items_other=(), insight=True):
    def item(price, airlines, stops, minutes, layovers=None):
        f = ["XX", airlines, [None] * (stops + 1), None, None, None, None, None, None, minutes, None, None, None,
             [[m, a, d] for m, a, d in layovers or []]]
        return [f, [[None, price]]]
    payload = [None] * 24
    payload[2] = [[item(*i) for i in items_best]] if items_best else None
    payload[3] = [[item(*i) for i in items_other]]
    if insight:
        payload[5] = [2, [None, 790], [None, 789], [None, -2], [None, 720], [None, 1000], 1, None, None, None,
                      [[[1785708000000, 683], [1791000000000, 790]]]]
    data = json.dumps(payload)
    return f"<html><script class=\"ds:1\">AF_initDataCallback({{key: 'ds:1', data:{data}, sideChannel: {{}}}});</script></html>"


def test_parse_reads_best_and_other_flights_and_price_insight():
    flights, insight = g.parse(page([(790, ["Swiss"], 1, 895, [(265, "ZRH", "ZRH")])],
                                    [(1138, ["Qatar Airways", "JAL"], 2, 1300), (900, ["AF"], 0, 800)]))
    assert flights == [
        {"price": 790, "airlines": "Swiss", "stops": 1, "duration_min": 895, "layovers": [(265, "ZRH", "ZRH")], "segments": None},
        {"price": 1138, "airlines": "Qatar Airways; JAL", "stops": 2, "duration_min": 1300, "layovers": None, "segments": None},
        {"price": 900, "airlines": "AF", "stops": 0, "duration_min": 800, "layovers": [], "segments": None},
    ]
    assert insight["low"] == 720 and insight["high"] == 1000
    assert insight["history"][0] == ("2026-08-03", 683)


def test_parse_without_insight_skips_flights_without_price():
    html = page([], [(900, ["AF"], 0, 800)], insight=False).replace("[[null, 900]]", "[]")
    html_ok = page([], [(900, ["AF"], 0, 800), (950, ["KL"], 0, 800)], insight=False).replace("[[null, 900]]", "[]")
    assert g.parse(html) == ([], None)
    assert [f["price"] for f in g.parse(html_ok)[0]] == [950]


def test_history_dates_do_not_depend_on_machine_timezone():
    # minuit à Paris (UTC+2) et minuit à Tokyo (UTC+9) le 3 août 2026, soit la veille en UTC
    html = page([(790, ["Swiss"], 1, 895)]).replace("[1785708000000, 683]", "[1785708000000, 683], [1785682800000, 683]")
    _, insight = g.parse(html)
    assert [d for d, _ in insight["history"][:2]] == ["2026-08-03", "2026-08-03"]


def test_parse_consent_page_raises():
    with pytest.raises(ValueError, match="consentement"):
        g.parse("<html><title>Avant de continuer</title></html>")


def test_layover_text():
    assert g.layover_text([(265, "HKG", "HKG"), (185, "CDG", "ORY")]) == "HKG 4 h 25, CDG 3 h 05 (→ ORY)"
    assert g.layover_text(None) == ""


def test_level():
    assert [g.level(p, 720, 1000) for p in (700, 800, 1100)] == ["bas", "habituel", "élevé"]


def test_plan_verifies_best_days_at_every_stay_then_open_jaw_then_calendar(make_search):
    s = make_search(stay_days=[9, 10, 11])
    previous = [quote(900), quote(650, origin="MRS", dest="HND", rf="KIX", rt="BCN"),
                quote(500, run_date="2027-01-01", dep="2027-05-02", ret="2027-05-12"),  # remplacé par le relevé suivant
                quote(800, run_date="2027-01-09", dep="2027-05-02", ret="2027-05-12")]
    probes = g.plan(s, Context("2027-01-10", previous=previous, google_budget=500), TODAY)
    assert probes[:6] == [("rt", "MRS", "HND", "2027-05-01", r) for r in ("2027-05-10", "2027-05-11", "2027-05-12")] + [
        ("rt", "BCN", "NRT", "2027-05-02", r) for r in ("2027-05-11", "2027-05-12", "2027-05-13")]
    assert probes[6:8] == [("ow", "MRS", "NRT", "2027-05-01"), ("ow", "NRT", "MRS", "2027-05-11")]
    assert len(probes) == len(set(probes))
    grid = set(g.calendar(s, g.date_pairs(s, TODAY)))
    assert len(grid) == 3 * 2 * 7 and grid <= set(probes)  # 3 jours x 2 départs x 7 aéroports, séjour du milieu (10 j)


def test_first_plan_without_history_is_the_calendar(make_search):
    s = make_search(stay_days=[13, 14, 15], destination_airports=["NRT", "HND", "KIX"])
    probes = g.plan(s, Context("2027-01-10", google_budget=30), TODAY)
    assert sorted(probes) == sorted(g.calendar(s, g.date_pairs(s, TODAY)))  # 3 jours x 2 x 3 = 18 cases, 14 j
    assert {g.date.fromisoformat(p[4]) - g.date.fromisoformat(p[3]) for p in probes} == {g.timedelta(days=14)}


def test_plan_respects_budget(search):
    # une requête par jour de départ (3 ici) reste pour le détail des retours
    assert len(g.plan(search, Context("2027-01-10", google_budget=10), TODAY)) == 7
    # au plus un tiers du budget
    assert len(g.plan(search, Context("2027-01-10", google_budget=6), TODAY)) == 4


def test_fixed_dates_keep_a_single_return_request(make_search):
    s = make_search(depart_to="2027-05-01")
    assert g.return_reserve(s, Context("2027-01-10", google_budget=30), TODAY) == 1
    assert len(g.plan(s, Context("2027-01-10", google_budget=10), TODAY)) == 9


def test_collect_builds_round_trips_open_jaws_and_reports_failures(make_search):
    s = make_search(passengers=2, depart_to="2027-05-01", destination_airports=["NRT", "KIX"], max_stops=1)

    def fake_fetch(client, search, probe):
        if probe == ("rt", "MRS", "KIX", "2027-05-01", "2027-05-11"):
            raise RuntimeError("timeout")
        if probe[0] == "rt":
            flights = [{"price": 1600, "airlines": "Swiss", "stops": 1, "duration_min": 900},
                       {"price": 1000, "airlines": "Cheap", "stops": 3, "duration_min": 2000}]
            return flights, {"low": 1400, "high": 2000, "history": [("2026-12-01", 1500)]}, "https://g/rt"
        price = 500 if probe[1] in ("BCN", "MRS") else 300
        return [{"price": price, "airlines": "AF", "stops": 0, "duration_min": 800}], None, f"https://g/{probe[1]}"

    ctx = Context("2027-01-10", previous=[quote(900)], google_budget=50, google_pause=(0, 0))  # open-jaw : autour d'un jour connu
    quotes, note = g.collect(s, ctx, fetch=fake_fetch, sleep=lambda _: None)
    rt = [q for q in quotes if q.kind == "indicatif"]  # page sans détail des vols : retour non vérifiable
    assert len(rt) == 3 and not [q for q in quotes if q.kind == "aller-retour"]
    # prix par personne, vol à 3 escales filtré
    assert all(q.price == 800 and q.price_level == "habituel" and q.typical_low == 700 for q in rt)
    assert rt[0].history == [("2026-12-01", 750)]
    ow = [q for q in quotes if q.kind == "2 allers simples"]
    assert ("BCN", "KIX", "MRS") in {(q.origin, q.return_from, q.return_to) for q in ow}
    assert all(q.price == 400 for q in ow)
    assert "timeout" in note and note.startswith(f"{len(g.plan(s, ctx, TODAY)) - 1}/")


def test_collect_stops_when_blocked_and_raises_if_nothing(search):
    def blocked(*_):
        raise ValueError("page sans résultats (consentement ou blocage)")
    ctx = Context("2027-01-10", google_budget=50, google_pause=(0, 0))
    with pytest.raises(RuntimeError, match="arrêt après 5 échecs"):
        g.collect(search, ctx, fetch=blocked, sleep=lambda _: None)


def test_run_cut_after_five_failures_is_incomplete(make_search):
    s = make_search(depart_to="2027-05-31", stay_days=[13, 14, 15])
    aller, retour = g.segments(ALLER, {}), g.segments(RETOUR, {})

    def collect(fails):
        calls = []

        def fake_fetch(client, search, probe):
            calls.append(probe)
            if fails(len(calls)):
                raise ValueError("list index out of range")
            return [{"price": 900, "airlines": "QR", "stops": 1, "duration_min": 900,
                     "segments": retour if probe[0] == "ret" else aller}], None, "https://g"
        ctx = Context("2027-01-10", google_budget=200, google_pause=(0, 0))
        quotes, note = g.collect(s, ctx, fetch=fake_fetch, sleep=lambda _: None)
        return ctx.bilan, quotes, note, calls

    bilan, quotes, note, calls = collect(lambda n: n > 170)  # 21/12 : coupé tard, plus de 80 % des requêtes avaient réussi
    assert bilan == Bilan(prevues=180, reussies=170, retours=0, arret=True) and not bilan.complet
    assert quotes and len(calls) == 175 and "arrêt après 5 échecs consécutifs" in note

    bilan, _, note, _ = collect(lambda n: n % 10 == 0)  # 90 % de réussite, retours lus : relevé normal
    assert bilan.complet and bilan.retours and note.startswith(f"{bilan.reussies}/{bilan.prevues} requêtes") and "list index" in note


@pytest.mark.parametrize("bilan, complet", [
    (Bilan(250, 250, 20), True), (Bilan(250, 200, 1), True),
    (Bilan(250, 199, 20), False),  # moins de 80 % de réussite
    (Bilan(250, 250, 0), False),  # aucun retour vérifié
    (Bilan(250, 245, 20, arret=True), False),
    (Bilan(0), True),  # rien à demander (toutes les combinaisons du jour déjà vues)
])
def test_bilan_complet(bilan, complet):
    assert bilan.complet is complet


def test_plan_starts_over_after_an_incomplete_run_of_the_day(search):
    first = g.plan(search, Context("2027-01-10", previous=[quote(700)], google_budget=500), TODAY)
    cut = [quote(700, source=g.NAME)]
    cut[0].kind = "indicatif"  # relevé incomplet : aucun prix vérifié, la relance reprend les mêmes requêtes
    assert g.plan(search, Context("2027-01-10", previous=[quote(700)], done_today=cut, google_budget=500), TODAY) == first


def test_collect_renews_the_connection_every_80_requests(make_search, monkeypatch):
    s = make_search(depart_to="2027-06-30", stay_days=[13, 14, 15])
    monkeypatch.setattr(g, "new_client", object)  # un objet neuf à chaque connexion
    clients = []

    def fake_fetch(client, search, probe):
        clients.append(client)
        return [], None, "https://g"
    g.collect(s, Context("2027-01-10", google_budget=200, google_pause=(0, 0)), fetch=fake_fetch, sleep=lambda _: None)
    assert len(clients) > 160 and len(set(map(id, clients))) == -(-len(clients) // 80)
    assert clients[79] is clients[0] and clients[80] is not clients[79]


def test_fetch_asks_google_for_the_checked_bag(make_search, monkeypatch):
    seen = {}
    real = g.create_query
    monkeypatch.setattr(g, "create_query", lambda **kw: seen.update(kw) or real(**kw))
    client = SimpleNamespace(get=lambda url, params, cookies: SimpleNamespace(text=page([(900, ["E"], 0, 800)])))
    g.fetch(client, make_search(checked_bag=True), ("rt", "BCN", "NRT", "2027-05-05", "2027-05-22"))
    assert seen["checked_bags"] == 1


def test_collect_keeps_only_layovers_within_hours_in_same_airport(make_search):
    s = make_search(depart_to="2027-05-01", destination_airports=["NRT"], layover_hours=[3, 6], no_airport_change=True)
    flights = [
        {"price": 700, "airlines": "A", "stops": 1, "duration_min": 900, "layovers": [(70, "TPE", "TPE")]},  # trop court
        {"price": 750, "airlines": "B", "stops": 1, "duration_min": 900, "layovers": [(240, "CDG", "ORY")]},  # change d'aéroport
        {"price": 800, "airlines": "C", "stops": 2, "duration_min": 900, "layovers": [(200, "HEL", "HEL"), (400, "DOH", "DOH")]},
        {"price": 850, "airlines": "D", "stops": 1, "duration_min": 900, "layovers": None},  # non vérifiable
        {"price": 900, "airlines": "E", "stops": 1, "duration_min": 900, "layovers": [(265, "HKG", "HKG")]},
    ]
    seen = []

    def fake_fetch(client, search, probe):
        seen.append(probe)
        return (flights, None, "https://g") if probe[0] == "rt" else ([], None, "https://g")
    quotes, _ = g.collect(s, Context("2027-01-10", google_budget=4, google_pause=(0, 0)), fetch=fake_fetch, sleep=lambda _: None)
    assert {(q.price, q.airlines, q.layovers) for q in quotes} == {(900, "E", "aller : HKG 4 h 25")}


def test_fetch_sends_layover_filter_on_both_legs(make_search):
    class FakeClient:
        def get(self, url, params, cookies):
            self.params = params
            return SimpleNamespace(text=page([(900, ["E"], 0, 800)]))
    client = FakeClient()
    g.fetch(client, make_search(layover_hours=[3, 6]), ("rt", "BCN", "NRT", "2027-05-05", "2027-05-22"))
    info = Info.FromString(base64.b64decode(client.params["tfs"]))
    assert [(d.min_layover_minutes, d.max_layover_minutes) for d in info.data] == [(180, 360), (180, 360)]


def seg(a, b, dep_day, dep, arr_day, arr, minutes, cie, num, name):
    """Vol tel que la page Google le donne (indices lus sur une page réelle du 2026-11-30)."""
    x = [None] * 23
    x[3], x[4], x[5], x[6] = a, f"Aéroport {a}", f"Aéroport {b}", b
    x[8], x[10], x[11], x[20], x[21], x[22] = dep, arr, minutes, dep_day, arr_day, [cie, num, None, name]
    return x


ALLER = ["QR", ["Qatar Airways"], [seg("BCN", "DOH", [2027, 5, 5], [9, 15], [2027, 5, 5], [16, 30], 375, "QR", "138", "Qatar Airways"),
                                   seg("DOH", "NRT", [2027, 5, 5], [20, 35], [2027, 5, 6], [12, 55], 620, "QR", "808", "Qatar Airways")]]
RETOUR = ["QR", ["Qatar Airways"], [seg("NRT", "DOH", [2027, 5, 22], [17, 25], [2027, 5, 22], [23, 0], 695, "QR", "809", "Qatar Airways"),
                                    seg("DOH", "BCN", [2027, 5, 23], [9], [2027, 5, 23], [14, 40], 400, "QR", "145", "Qatar Airways")]]


def test_segments_give_cities_countries_local_and_france_times_and_waits():
    aller = g.segments(ALLER, {"DOH": "Doha"})
    assert [(s["from"], s["from_city"], s["from_country"], s["to"], s["to_country"]) for s in aller] == [
        ("BCN", "Barcelone", "Espagne", "DOH", "Qatar"), ("DOH", "Doha", "Qatar", "NRT", "Japon")]
    assert (aller[0]["airline"], aller[0]["flight"], aller[0]["wait"], aller[1]["wait"]) == ("Qatar Airways", "QR 138", 245, None)
    # Départ de Barcelone = heure de Paris ; Doha est 1 h devant, Tokyo 7 h devant (heure d'été).
    assert (aller[0]["dep"], aller[0]["dep_fr"], aller[0]["arr_fr"]) == ("2027-05-05T09:15", "2027-05-05T09:15", "2027-05-05T15:30")
    assert (aller[1]["dep_fr"], aller[1]["arr"], aller[1]["arr_fr"]) == ("2027-05-05T19:35", "2027-05-06T12:55", "2027-05-06T05:55")


def test_return_segments_take_france_time_from_the_arrival():
    retour = g.segments(RETOUR, {})
    assert retour[1]["arr_fr"] == "2027-05-23T14:40" and retour[1]["dep"] == "2027-05-23T09:00"
    assert (retour[0]["dep_fr"], retour[0]["wait"]) == ("2027-05-22T10:25", 600)
    assert retour[0]["to_city"] == "Aéroport DOH"  # ville inconnue : nom de l'aéroport


def test_segments_without_france_end_or_details():
    assert g.segments(["X", [], [seg("NRT", "KIX", [2027, 5, 7], [8], [2027, 5, 7], [9, 10], 70, "JL", "1", "JAL")]], {})[0]["dep_fr"] is None
    assert g.segments(["X", [], [None]], {}) is None


def test_with_selected_adds_the_chosen_outbound_to_the_first_leg(make_search):
    from fast_flights import FlightQuery, Passengers, create_query
    q = create_query(flights=[FlightQuery(date="2027-05-05", from_airport="BCN", to_airport="NRT"),
                              FlightQuery(date="2027-05-22", from_airport="NRT", to_airport="BCN")],
                     trip="round-trip", seat="economy", passengers=Passengers(adults=1), currency="EUR", language="fr")
    raw = base64.b64decode(g.with_selected(q, g.segments(ALLER, {})))
    info = Info.FromString(raw)
    assert [d.date for d in info.data] == ["2027-05-05", "2027-05-22"] and info.trip == q.pb().trip
    assert b"QR" in raw and b"808" in raw and b"DOH" in raw


def test_collect_details_the_return_of_each_day_best_round_trip(make_search):
    s = make_search(depart_to="2027-05-01", destination_airports=["NRT"], origins=["Barcelone"])
    aller, retour = g.segments(ALLER, {}), g.segments(RETOUR, {})
    seen = []

    def fake_fetch(client, search, probe):
        seen.append(probe)
        if probe[0] == "ret":
            return [{"price": 950, "airlines": "QR", "stops": 1, "duration_min": None, "layovers": [(600, "DOH", "DOH")],
                     "segments": retour}], None, "https://g/ret"
        if probe[0] == "rt":
            return [{"price": 900, "airlines": "QR", "stops": 1, "duration_min": 900, "segments": aller}], None, "https://g/rt"
        return [], None, "https://g/ow"
    quotes, note = g.collect(s, Context("2027-01-10", google_budget=8, google_pause=(0, 0)), fetch=fake_fetch, sleep=lambda _: None)
    (q,) = [q for q in quotes if q.kind == "aller-retour"]
    detail = json.loads(q.segments)
    assert [x["flight"] for x in detail["aller"]] == ["QR 138", "QR 808"] and detail["retour"][0]["flight"] == "QR 809"
    assert q.link == "https://g/rt | https://g/ret" and q.price == 950
    assert [p for p in seen if p[0] == "ret"] == [("ret", "BCN", "NRT", "2027-05-01", "2027-05-11", aller)]
    assert note.startswith(f"{len(seen)}/{len(seen)}")


def test_return_page_price_updates_google_price_level(make_search):
    s = make_search(depart_to="2027-05-01", destination_airports=["NRT"], origins=["Barcelone"])
    aller, retour = g.segments(ALLER, {}), g.segments(RETOUR, {})

    def fake_fetch(client, search, probe):
        if probe[0] == "ret":
            return [{"price": 1100, "airlines": "QR", "stops": 1, "duration_min": None, "layovers": [(600, "DOH", "DOH")],
                     "segments": retour}], None, "https://g/ret"
        if probe[0] == "rt":
            return [{"price": 900, "airlines": "QR", "stops": 1, "duration_min": 900, "segments": aller}], \
                {"low": 700, "high": 1000, "history": []}, "https://g/rt"
        return [], None, "https://g/ow"
    quotes, _ = g.collect(s, Context("2027-01-10", google_budget=8, google_pause=(0, 0)), fetch=fake_fetch, sleep=lambda _: None)
    (q,) = [q for q in quotes if q.kind == "aller-retour"]
    assert q.price == 1100 and q.price_level == "élevé"  # niveau recalculé sur le prix du billet complet


def test_calendar_covers_every_pair_every_day_over_two_days_of_runs(make_search):
    # fenêtre réelle : 5 avril - 5 juin sans dimanche, 2 départs x 3 arrivées = 324 cases, 250 requêtes par relevé
    s = make_search(depart_from="2027-04-05", depart_to="2027-06-05", stay_days=[13, 14, 15],
                    destination_airports=["NRT", "HND", "KIX"], depart_weekdays=["lundi", "mardi", "mercredi", "jeudi",
                                                                                 "vendredi", "samedi"])
    days = [g.date(2027, 4, 5) + g.timedelta(days=i) for i in range(30)]
    best = [quote(600 + i, origin="BCN", dest="NRT", dep=d.isoformat(), ret=(d + g.timedelta(days=14)).isoformat())
            for i, d in enumerate(days) if d.weekday() != 6]
    grid = set(g.calendar(s, g.date_pairs(s, TODAY)))
    assert len(grid) == 54 * 6
    seen = set()
    for day in (TODAY, TODAY + g.timedelta(days=1)):
        for evening in (False, True):
            ctx = Context(day.isoformat(), previous=best, done_today=[quote(1, source=g.NAME)] if evening else [], google_budget=250)
            probes = g.plan(s, ctx, day)
            assert len(probes) == 250 - 20  # 20 pages retour gardées
            assert len({p[3] for p in probes[:20 * 3]}) == 20  # 20 meilleurs jours x 3 durées
            seen |= set(probes)
    assert grid <= seen

def test_plan_open_jaw_alternates_legs_from_cheapest_origins(make_search):
    s = make_search(origins=["Barcelone", "Marseille", "Nice"])
    ctx = Context("2027-01-10", previous=[quote(650, origin="MRS")], google_budget=500)
    ow = [p for p in g.plan(s, ctx, TODAY) if p[0] == "ow"]
    assert ow[:2] == [("ow", "MRS", "NRT", "2027-05-01"), ("ow", "NRT", "MRS", "2027-05-11")]
    assert {p[1] for p in ow[::2]} == {"MRS", "BCN"}  # 2 villes de départ, la moins chère d'abord


def test_evening_plan_skips_combinations_already_priced_today(search):
    morning = [quote(700, source=g.NAME, dep=dep, ret=ret, dest=d)
               for d in ("NRT", "HND") for dep, ret in (("2027-05-01", "2027-05-11"), ("2027-05-02", "2027-05-12"))]
    first = g.plan(search, Context("2027-01-10", previous=morning, google_budget=500), TODAY)
    second = g.plan(search, Context("2027-01-10", previous=morning, done_today=morning, google_budget=500), TODAY)
    done = {("rt", q.origin, q.dest, q.depart_date, q.return_date) for q in morning}
    assert done <= set(first) and not done & set(second)
    assert {p[3] for p in first if p[0] == "ow"} != {p[3] for p in second if p[0] == "ow"}  # autres paires d'open-jaw

def test_return_leg_must_respect_layover_rules(make_search):
    s = make_search(depart_to="2027-05-02", destination_airports=["NRT"], origins=["Barcelone"], layover_hours=[3, 6])
    aller, retour = g.segments(ALLER, {}), g.segments(RETOUR, {})

    def run(back_wait):
        def fake_fetch(client, search, probe):
            if probe[0] == "ret":
                return [{"price": 760, "airlines": "QR", "stops": 1, "duration_min": None,
                         "layovers": [(back_wait, "DOH", "DOH")], "segments": retour}], None, "https://g/ret"
            if probe[0] == "rt":
                price = 700 if probe[3] == "2027-05-01" else 800
                return [{"price": price, "airlines": "QR", "stops": 1, "duration_min": 900,
                         "layovers": [(240, "DOH", "DOH")], "segments": aller}], None, "https://g/rt"
            return [], None, "https://g/ow"
        quotes, _ = g.collect(s, Context("2027-01-10", google_budget=5, google_pause=(0, 0)), fetch=fake_fetch,
                              sleep=lambda _: None)  # budget 5 : 4 requêtes (2 allers-retours), 1 seul retour vérifié
        return {(q.depart_date, q.kind): q.price for q in quotes}

    # retour avec 11 h 25 d'escale : l'offre est écartée ; le jour dont le retour n'a pas été vu reste indicatif
    assert run(685) == {("2027-05-02", "indicatif"): 800}
    # retour dans la règle : prix de la page retour (celui du billet complet)
    assert run(240) == {("2027-05-01", "aller-retour"): 760, ("2027-05-02", "indicatif"): 800}
