"""Google Flights via fast-flights : aucune clé, aucun quota payant.

fast-flights construit l'URL de recherche ; la lecture de la page est faite ici car
fast-flights ignore les « meilleurs vols » (payload[2]) et l'indicateur de prix (payload[5]).
Les open-jaw multi-destinations ne sont pas dans la page initiale : on les compose
avec deux allers simples.
"""
import base64
import json
import logging
import random
import time
from datetime import UTC, date, datetime, timedelta

from fast_flights import FlightQuery, Passengers, create_query
from primp import Client
from selectolax.lexbor import LexborHTMLParser

from ..airports import ALLOWED_ORIGIN_AIRPORTS, city_name, country_name
from ..config import passes_filters
from ..models import INDICATIVE, Leg, Quote, SourceBlocked, combine_one_ways, date_pairs, dump_segments

log = logging.getLogger("tracker")  # journal du run (stderr), configuré par __main__

NAME = "Google Flights"
URL = "https://www.google.com/travel/flights"
# Refus des cookies : sans lui, une IP européenne reçoit la page de consentement.
COOKIES = {"SOCS": "CAESHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmZyIAEaBgiAo_CmBg"}
MAX_CONSECUTIVE_ERRORS = 5
MIN_SUCCESS_RATE = 0.10  # en dessous : Google bloque (IP de GitHub Actions), le relevé ne vaut rien
BEST_DAYS = 20  # jours de départ les moins chers du calendrier, vérifiés à chaque relevé (chaque durée, retour lu)
OPEN_JAW_DATE_PAIRS = 3  # paires de dates testées en open-jaw (le relevé du soir prend les 3 suivantes)
OPEN_JAW_ORIGINS = 2  # villes de départ les moins chères : 2 x départs x aéroports requêtes par paire
# Détail des retours : 1 requête par jour de départ (les moins chers d'abord), au plus BEST_DAYS et un tiers du budget.
RETURN_SHARE = 3
# Google ferme la connexion HTTP/2 vers la 100e requête (avertissement « h2 connection driver error ») : on la renouvelle avant.
RECONNECT_EVERY = 80


def new_client() -> Client:
    return Client(impersonate="chrome_145", impersonate_os="macos", referer=True, cookie_store=True)


def _day(ms: int) -> str:
    """Horodatage Google (minuit dans un fuseau local) -> jour, quel que soit le fuseau de la machine."""
    return datetime.fromtimestamp(ms / 1000 + 12 * 3600, UTC).date().isoformat()


def _local(day, hm) -> datetime:
    """[AAAA, M, J] et [h, min] Google (l'heure ou la minute nulle est omise) -> date et heure locales."""
    h, m = ((hm or []) + [None, None])[:2]
    return datetime(*day, h or 0, m or 0)


def _iso(t: datetime | None) -> str | None:
    return t.isoformat(timespec="minutes") if t else None


def segments(f, cities: dict) -> list[dict] | None:
    """Vols d'un trajet : villes, heures locales et heures de France, compagnie, numéro, attente avant le suivant.

    Heures de France : les départs autorisés (France, Barcelone) sont à l'heure de Paris ; on part de ce bout du trajet
    et on avance (ou recule) avec la durée de chaque vol. Les attentes se lisent en heure locale (même ville).
    None si la page ne détaille pas les vols."""
    try:
        legs = [(x[3], x[6], _local(x[20], x[8]), _local(x[21], x[10]), int(x[11]), x[22] or [None] * 4, x[4], x[5])
                for x in f[2]]
    except (IndexError, TypeError, ValueError):
        return None
    if not legs:
        return None
    fr = [[None, None] for _ in legs]
    if legs[0][0] in ALLOWED_ORIGIN_AIRPORTS:
        shift = timedelta(0)
        for i, (_, _, dep, arr, minutes, *_rest) in enumerate(legs):
            fr[i][0] = dep + shift
            fr[i][1] = fr[i][0] + timedelta(minutes=minutes)
            shift = fr[i][1] - arr
    elif legs[-1][1] in ALLOWED_ORIGIN_AIRPORTS:
        shift = timedelta(0)
        for i in reversed(range(len(legs))):
            _, _, dep, arr, minutes, *_rest = legs[i]
            fr[i][1] = arr + shift
            fr[i][0] = fr[i][1] - timedelta(minutes=minutes)
            shift = fr[i][0] - dep
    out = []
    for i, (a, b, dep, arr, minutes, cie, a_name, b_name) in enumerate(legs):
        nxt = legs[i + 1][2] if i + 1 < len(legs) else None
        out.append({
            "from": a, "from_city": cities.get(a) or city_name(a) or a_name, "from_country": country_name(a),
            "to": b, "to_city": cities.get(b) or city_name(b) or b_name, "to_country": country_name(b),
            "dep": _iso(dep), "arr": _iso(arr), "dep_fr": _iso(fr[i][0]), "arr_fr": _iso(fr[i][1]), "minutes": minutes,
            "airline": (cie + [None] * 4)[3] or "", "flight": " ".join(str(p) for p in cie[:2] if p),
            "wait": int((nxt - arr).total_seconds() // 60) if nxt else None,
        })
    return out


def _cities(payload, f) -> dict:
    """Code IATA -> ville, d'après la page (filtre des escales et détail des escales du vol)."""
    cities = {}
    try:
        cities.update((c, n) for c, n in payload[7][2][0] if c and n)
    except (IndexError, TypeError, ValueError):
        pass
    for l in (f[13] if len(f) > 13 else None) or []:
        if len(l) > 7:
            cities.update({l[1]: l[5], l[2]: l[7]})
    return {c: n for c, n in cities.items() if isinstance(c, str) and isinstance(n, str)}


def parse(html: str) -> tuple[list[dict], dict | None]:
    """Page Google Flights -> (vols, indicateur de prix). Lève ValueError si la page n'a pas de résultats."""
    script = LexborHTMLParser(html).css_first(r"script.ds\:1")
    if script is None:
        raise ValueError("page sans résultats (consentement ou blocage)")
    data = script.text().split("data:", 1)[1].rsplit(",", 1)[0]
    if data.endswith("errorHasStatus: true"):
        return [], None
    payload = json.loads(data)
    flights = []
    for block in (payload[2], payload[3]):
        for item in (block[0] if block else None) or []:
            try:
                f, price = item[0], item[1][0][1]
            except (IndexError, TypeError):  # vol affiché sans prix
                continue
            if price:
                stops = len(f[2]) - 1
                layovers = [(l[0], l[1], l[2]) for l in (f[13] if len(f) > 13 else None) or []]
                flights.append({
                    "price": price, "airlines": "; ".join(f[1] or []), "stops": stops, "duration_min": f[9],
                    "layovers": layovers if layovers or not stops else None,  # None : escales non détaillées
                    "segments": segments(f, _cities(payload, f)),
                })
    insight = None
    s = payload[5] if len(payload) > 5 else None
    if s and s[4] and s[5]:
        history = s[10][0] if len(s) > 10 and s[10] else []
        insight = {
            "low": s[4][1], "high": s[5][1],
            "history": [(_day(ts), p) for ts, p in history],
        }
    return flights, insight


def layover_text(layovers) -> str:
    return ", ".join(f"{arr} {m // 60} h {m % 60:02d}" + (f" (→ {dep})" if dep != arr else "") for m, arr, dep in layovers or [])


def level(price: float, low: float, high: float) -> str:
    return "bas" if price < low else "élevé" if price > high else "habituel"


def return_reserve(search, ctx, today: date) -> int:
    """Requêtes gardées pour la page « retour » : une par meilleur jour de départ, plafonnées à budget // RETURN_SHARE."""
    return min(len({dep for dep, _ in date_pairs(search, today)}), BEST_DAYS, ctx.google_budget // RETURN_SHARE)


def calendar(search, pairs) -> list[tuple]:
    """Grille du calendrier : chaque paire d'aéroports à chaque jour de départ, séjour du milieu (14 j pour 13 à 15).

    Le calendrier de Google (RPC GetCalendarGraph) exige un jeton anti-robot du navigateur : une page par case."""
    stays = sorted(search.stay_days)
    mid = stays[len(stays) // 2] if stays else 0
    ret_of = {}
    for dep, ret in pairs:
        gap = abs((date.fromisoformat(ret) - date.fromisoformat(dep)).days - mid)
        if dep not in ret_of or gap < ret_of[dep][0]:
            ret_of[dep] = (gap, ret)
    return [("rt", o, d, dep, ret) for dep, (_, ret) in sorted(ret_of.items())
            for o in search.origin_airports for d in search.dest_airports]


def plan(search, ctx, today: date) -> list[tuple]:
    """Requêtes du jour, par priorité : les BEST_DAYS jours de départ les moins chers connus, chacun à chaque durée sur
    sa paire d'aéroports la moins chère ; open-jaw autour d'eux ; puis le calendrier (chaque paire à chaque jour),
    qui reprend d'un relevé à l'autre où le précédent s'est arrêté."""
    pairs = date_pairs(search, today)
    valid = set(pairs)
    origins, dests = search.origin_airports, search.dest_airports
    latest = {}  # dernier prix connu de chaque combinaison, par source (historique de la recherche et sources du jour)
    for q in sorted(ctx.previous + ctx.quotes_so_far, key=lambda q: q.run_date):
        if ((q.depart_date, q.return_date) in valid and q.origin in origins and q.return_to in origins
                and q.dest in dests and q.return_from in dests):
            latest[(q.source, q.combo)] = q
    cheapest = {}  # jour de départ -> offre la moins chère
    for q in latest.values():
        if q.depart_date not in cheapest or q.price < cheapest[q.depart_date].price:
            cheapest[q.depart_date] = q
    best = sorted(cheapest.values(), key=lambda q: q.price)[:BEST_DAYS]
    probes = [("rt", q.origin, q.dest, dep, ret) for q in best for dep, ret in pairs if dep == q.depart_date]

    done = {("rt", q.origin, q.dest, q.depart_date, q.return_date) for q in ctx.done_today if q.source == NAME}
    best_pairs = list(dict.fromkeys((q.depart_date, q.return_date) for q in best))
    start = OPEN_JAW_DATE_PAIRS if ctx.done_today else 0  # 2e relevé du jour : les paires suivantes
    cheap_origins = list(dict.fromkeys([q.origin for q in best] + origins))[:OPEN_JAW_ORIGINS]
    for dep, ret in best_pairs[start:start + OPEN_JAW_DATE_PAIRS]:
        for o in cheap_origins:  # aller et retour alternés : chaque paire de requêtes compose déjà des open-jaw
            for d in dests:
                probes += [("ow", o, d, dep), ("ow", d, o, ret)]

    budget = ctx.google_budget - return_reserve(search, ctx, today)
    grid = calendar(search, pairs)
    # Fenêtre tournante sans état : le relevé n° k (2 par jour) commence à k x sa part du budget.
    # ponytail: suppose 2 relevés par jour et un budget stable ; un relevé manqué laisse sa fenêtre au tour suivant.
    share = max(1, budget - BEST_DAYS * max(1, len(search.stay_days))
                - OPEN_JAW_DATE_PAIRS * OPEN_JAW_ORIGINS * len(dests) * 2)
    first = (today.toordinal() * 2 + bool(ctx.done_today)) * share % len(grid) if grid else 0
    return [p for p in dict.fromkeys(probes + grid[first:] + grid[:first]) if p not in done][:budget]


def _field(number: int, payload: bytes) -> bytes:
    """Champ protobuf de longueur variable (le module fast-flights ne connaît pas le vol choisi)."""
    def varint(n):
        out = b""
        while n > 0x7F:
            out, n = out + bytes([n & 0x7F | 0x80]), n >> 7
        return out + bytes([n])
    return varint(number << 3 | 2) + varint(len(payload)) + payload


def with_selected(query, chosen: list[dict]) -> str:
    """`tfs` de la page « retour » : l'aller choisi (champ 4 du premier trajet) fait afficher les retours de cette offre."""
    info = query.pb()
    first, rest = info.data[0], list(info.data[1:])
    picked = b"".join(_field(4, b"".join(_field(n, str(v).encode()) for n, v in (
        (1, s["from"]), (2, s["dep"][:10]), (3, s["to"]), (5, s["flight"].split(" ")[0]), (6, s["flight"].split(" ")[-1]))))
        for s in chosen)
    del info.data[:]
    raw = info.SerializeToString() + _field(3, first.SerializeToString() + picked)
    raw += b"".join(_field(3, d.SerializeToString()) for d in rest)
    return base64.b64encode(raw).decode()


def fetch(client, search, probe) -> tuple[list[dict], dict | None, str]:
    if probe[0] in ("rt", "ret"):
        o, d, dep, ret = probe[1:5]
        legs, trip = [(o, d, dep), (d, o, ret)], "round-trip"
    else:
        _, a, b, day = probe
        legs, trip = [(a, b, day)], "one-way"
    # Durée max filtrée après coup : envoyée à Google, elle supprime l'indicateur de prix.
    # Durée d'escale envoyée à Google (s'applique aussi au retour, qu'on ne voit pas) et revérifiée après coup.
    lo, hi = (round(h * 60) for h in search.layover_hours) if search.layover_hours else (None, None)
    query = create_query(
        flights=[FlightQuery(date=day, from_airport=a, to_airport=b, min_layover_minutes=lo, max_layover_minutes=hi)
                 for a, b, day in legs],
        trip=trip, seat=search.cabin, passengers=Passengers(adults=search.passengers),
        currency=search.currency, language="fr", max_stops=search.max_stops,
        checked_bags=1 if search.checked_bag else 0,
    )
    params = query.params()
    if probe[0] == "ret":
        params["tfs"] = with_selected(query, probe[5])
    html = client.get(URL, params=params, cookies=COOKIES).text
    flights, insight = parse(html)
    return flights, insight, f"{URL}/search?tfs={params['tfs']}&hl={params['hl']}&curr={params['curr']}"


def collect(search, ctx, fetch=fetch, sleep=time.sleep):
    today = date.fromisoformat(ctx.run_date)
    probes = plan(search, ctx, today)
    client = new_client()
    pax = search.passengers
    quotes, outs, backs = [], [], []
    done = errors = consecutive = 0
    last_error = ""
    for i, probe in enumerate(probes):
        if i:
            sleep(random.uniform(*ctx.google_pause))
        if i and i % RECONNECT_EVERY == 0:
            client = new_client()
        try:
            flights, insight, url = fetch(client, search, probe)
            consecutive = 0
        except Exception as e:  # une requête ratée ne doit pas arrêter les autres
            log.warning("google %s : %s", probe[:4], e)
            errors, consecutive, last_error = errors + 1, consecutive + 1, str(e)
            if consecutive >= MAX_CONSECUTIVE_ERRORS:
                break
            continue
        finally:
            done += 1
        flights = [f for f in flights
                   if passes_filters(search, f["stops"], f["duration_min"], f["airlines"], f.get("layovers"))]
        if not flights:
            continue
        best = min(flights, key=lambda f: f["price"])
        price = round(best["price"] / pax, 2)
        if probe[0] == "ow":
            leg = Leg(NAME, probe[1], probe[2], probe[3], price, best["airlines"], best["stops"], best["duration_min"], url,
                      layover_text(best.get("layovers")), best.get("segments"))
            (outs if probe[1] in search.origin_airports else backs).append(leg)
            continue
        _, o, d, dep, ret = probe
        quote = Quote(
            run_date=ctx.run_date, search=search.name, source=NAME, kind="aller-retour",
            origin=o, dest=d, return_from=d, return_to=o, depart_date=dep, return_date=ret, price=price,
            airlines=best["airlines"], stops=best["stops"], duration_min=best["duration_min"], link=url,
            segments=dump_segments(best.get("segments")),
        )
        if best.get("layovers"):
            quote.layovers = f"aller : {layover_text(best['layovers'])}"
        if insight:
            quote.typical_low, quote.typical_high = round(insight["low"] / pax, 2), round(insight["high"] / pax, 2)
            quote.price_level = level(quote.price, quote.typical_low, quote.typical_high)
            quote.history = [(day, round(p / pax, 2)) for day, p in insight["history"]]
        quotes.append(quote)
    quotes += combine_one_ways(search, outs, backs, ctx.run_date)

    # Retour détaillé : page « retour » du meilleur aller-retour de chaque jour de départ (Google ne détaille que l'aller).
    best_per_day: dict = {}
    for q in sorted((q for q in quotes if q.kind == "aller-retour" and q.segments), key=lambda q: q.price):
        best_per_day.setdefault(q.depart_date, q)
    returns = sorted(best_per_day.values(), key=lambda q: q.price)[:return_reserve(search, ctx, today)]
    if consecutive >= MAX_CONSECUTIVE_ERRORS:
        returns = []
    verified = set()
    for q in returns:
        sleep(random.uniform(*ctx.google_pause))
        if done % RECONNECT_EVERY == 0:
            client = new_client()
        aller = json.loads(q.segments)["aller"]
        try:
            flights, _, url = fetch(client, search, ("ret", q.origin, q.dest, q.depart_date, q.return_date, aller))
        except Exception as e:
            log.warning("google retour %s %s→%s : %s", q.depart_date, q.origin, q.dest, e)
            errors, last_error = errors + 1, str(e)
            continue
        finally:
            done += 1
        back = min((f for f in flights if f.get("segments")
                    and passes_filters(search, f["stops"], None, f["airlines"], f.get("layovers"))),
                   key=lambda f: f["price"], default=None)
        if back:
            q.price = round(back["price"] / pax, 2)  # page retour : prix du billet complet avec ce retour
            if q.typical_low is not None:
                q.price_level = level(q.price, q.typical_low, q.typical_high)
            q.segments = dump_segments(aller, back["segments"])
            q.link += f" | {url}"
            verified.add(id(q))
        else:  # aucun retour dans les règles (escales, attente, compagnies) : offre écartée
            quotes.remove(q)
    for q in quotes:  # Google ne filtre que l'aller : retour non vu = prix indicatif (calendrier seulement)
        if q.kind == "aller-retour" and id(q) not in verified:
            q.kind = INDICATIVE
    probes = probes + returns
    ctx.google_used += done

    note = f"{done - errors}/{len(probes)} requêtes réussies"
    if consecutive >= MAX_CONSECUTIVE_ERRORS:
        note += f", arrêt après {consecutive} échecs consécutifs"
    if errors:
        note += f" (dernière erreur : {last_error[:120]})"
    if probes and done - errors < MIN_SUCCESS_RATE * len(probes):  # requêtes prévues : l'arrêt après 5 échecs compte
        raise SourceBlocked(note)
    if not quotes and errors:
        raise RuntimeError(note)
    return quotes, note
