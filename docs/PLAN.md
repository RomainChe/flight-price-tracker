# PLAN — flight-price-tracker

## 1. Plan général

- **Objectif** : suivre chaque jour, gratuitement, les prix des vols aller-retour pour le voyage au Japon (5–22 mai 2027, plus une recherche flexible avril–juin) et recevoir chaque matin un conseil ACHETER / ATTENDRE / SURVEILLER par e-mail.
- **Périmètre** : départs Barcelone ou France, sources gratuites (Google Flights via fast-flights, Travelpayouts), historique CSV commité, recherche ponctuelle par formulaire GitHub, données lues par l'onglet Voyages de JARVIS.
- **Stack** : Python 3.12 (stdlib + fast-flights, PyYAML, pytest), GitHub Actions (dépôt public), relevés lancés par le mini-PC de JARVIS.

## 2. Implémentation par étapes

Étapes terminées (archivées) :

1. Suivi quotidien de base (oct. 2026) : 2 sources, CSV, analyse, expert, e-mail HTML, cron. Critère : `python -m pytest -q` vert et e-mail reçu.
2. Recherche ponctuelle et diagnostic (oct. 2026) : `search.yml`, `tracker.adhoc`, `tracker.diagnose`, séjours Travelpayouts à ±2 jours. Critère : formulaire lancé, e-mail reçu.
3. Règles d'escales (nov. 2026) : Google seul juge quand escales/durée contrôlées, prix Travelpayouts « indicatifs », recherche flexible. Critère : tests d'escales verts.
4. Voyages v2 pour JARVIS (déc. 2026) : vols détaillés aller + retour, 3 suivis actifs, `no_return_weekdays`, relevé du soir, budget Google partagé, journal au contrat de l'onglet Logs. Critère : tests verts, calendrier JARVIS rempli.
5. Déclenchement par le mini-PC (12 déc. 2026) : `workflow_dispatch` à heure fixe, crons sautés si `MINIPC_DISPATCH=on`. Critère : run `workflow_dispatch` vert.

Étape en cours :

6. Entretien et durcissement. Critère : `python -m pytest -q` vert, aucun avertissement dans les annotations des runs, docs alignées sur le code.

## 3. Checklist

- [x] Étape 1 : suivi quotidien de base
- [x] Étape 2 : recherche ponctuelle et diagnostic
- [x] Étape 3 : règles d'escales
- [x] Étape 4 : Voyages v2
- [x] Étape 5 : déclenchement par le mini-PC
- [x] 1. Check-up décembre 2026 : docs resynchronisées, code mort (`dest_country`), indicateur Google recalculé sur le prix de la page « retour »
- [x] 2. Actions GitHub en Node 24 (`checkout@v5`, `setup-python@v6`, `upload-artifact@v7`) dans `daily.yml` et `search.yml`
- [x] 3. Épingler dans `requirements.txt` les paquets importés directement (`primp` 2.0.1, `selectolax` 0.4.13, `protobuf` 7.36.2)
- [x] 4. `daily.yml` : `persist-credentials: false` au checkout, jeton d'écriture seulement à l'étape de commit (aussi `persist-credentials: false` dans `search.yml`)
- [ ] 6. Après merge : run manuel de `daily.yml` en dry-run (aucun e-mail), sans annotation « Node.js 20 is deprecated » et commit de l'historique sauté
- [x] 7. Voyage à deux du samedi au samedi : `passengers: 2`, recherche flexible à 14 jours avec retour le samedi, recherche du 5–22 mai en pause (2026-12-13)
- [x] 8. Relevé local (plan 21 T2 de JARVIS, 2026-12-20) : `--data`, `depart_weekdays`, séjours de 13 à 15 jours, bagage en soute, moins de 10 % de requêtes Google réussies = ERROR et code 1, Google coupé dans `config.yaml`
- [x] 9. Calendrier Google (plan 21 T5 de JARVIS, 2026-12-20) : chaque paire d'aéroports à chaque jour de départ, grille tournante sur ~3 jours, les 20 meilleurs jours vérifiés à chaque durée ; aucune dépendance ajoutée
- [x] 10. Relevé incomplet (plan 23 T1 de JARVIS, 2026-12-22) : bilan de chaque relevé Google, prix d'un relevé incomplet gardés en indicatif, code de sortie 3 (JARVIS relance une fois)
- [ ] 11. Jeton d'écriture dans un job à part de `daily.yml` (plan 23 T5 de JARVIS) : codé le 2026-12-23, à valider par le premier relevé réel (commit de l'historique par le job `historique`)
- [x] 12. E-mail utile sans prix vérifié (2026-12-24) : les 5 prix indicatifs les moins chers, marqués « indicatif, escales non vérifiées », et l'absence de relevé Google signalée, sans décision, alerte, courbe ni analyse
- [x] 13. Recherche ponctuelle sans Google sur GitHub (2026-12-24) : `tracker.adhoc` le coupe quand `GITHUB_ACTIONS=true` et le garde en local, l'e-mail le dit
- [x] 14. Recherche terminée sans échec (2026-12-24) : une recherche sans départ futur est sautée (log INFO) ; s'il n'en reste aucune, le run réussit sans e-mail
- [x] 15. Plus de départs déjà passés (2026-12-24) : le cache Travelpayouts répond par mois entier, ses départs passés ou du jour sont écartés
- [ ] 5. Recalibrer le barème de `expert.py` quand l'historique couvrira une saison (printemps 2027)

## 4. Progression

17 / 20 cases cochées : **85 %**.

## 5. Prochaines actions

1. Tâche 6 : après le merge de la PR du check-up, lancer `daily.yml` à la main avec `dry_run` coché (aucun e-mail, historique intact) et vérifier qu'aucune annotation Node 20 n'apparaît. Le prochain relevé réel validera le `push` par `GH_TOKEN`.
2. Tâche 5 : recalibrer le barème de `expert.py` au printemps 2027.
3. Après le voyage (fin mai 2027) : mettre les recherches en `paused: true` ou décider de la suite.

## Décisions

- 2026-12-22 : relevé Google incomplet = arrêt après 5 échecs de suite, moins de 80 % de réussite ou aucun retour vérifié (remplace le seuil de 10 %, qui laissait passer les relevés coupés du 21/12). Ses prix sont stockés en `indicatif` : une seule règle, déjà respectée par JARVIS et trip-planner.
- 2026-12-20 : calendrier natif de Google (RPC `GetCalendarGraph`) inutilisable, il exige un jeton anti-robot du navigateur (erreur 13, testé ce jour) ; la bibliothèque fli 0.11.1 fait elle aussi une page par date, donc pas installée. Grille tournante choisie par le propriétaire (plutôt que 636 requêtes d'un coup ou une page multi-aéroports qui ne couvre que 5 paires sur 12).
- 2026-12-20 : Google Flights coupé sur GitHub Actions (`max_requests: 0`), ses IP y sont bloquées depuis le 16/12 ; relevé Google en local par le mini-PC (`--data` hors du dépôt). Seuil de blocage : 10 % des requêtes prévues, car l'arrêt après 5 échecs de suite coupe le relevé tôt.

- CSV plutôt que SQLite (diff git minimal) ; Google Flights seul juge des escales ; historique de l'an dernier retiré (Travelpayouts ne le renvoyait jamais) ; relevés lancés par le mini-PC car les crons GitHub partent avec 1 à 6 h de retard.
- 2026-12-12 : actions en Node 24 (`checkout@v5`, `setup-python@v6`, `upload-artifact@v7`, dernière majeure, même usage) ; `primp`, `selectolax`, `protobuf` épinglés aux versions du `.venv` ; checkout sans jeton persistant, jeton passé seulement à l'étape de commit (le job garde `contents: write`, GitHub ne règle pas les permissions par étape).
- 2026-12-12 : skill `flight-tracker` (hors dépôt, `~/.claude/skills/flight-tracker`) réparée.
