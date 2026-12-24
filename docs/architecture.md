# Architecture de Flight Price Tracker

## Dossiers

```text
flight-price-tracker/
├── config.yaml              trajets, dates, filtres, seuils (aucun secret)
├── data/prices.csv          historique des relevés (ajout seul, commité par le workflow)
├── tracker/
│   ├── __main__.py          orchestration : sources → stockage → analyse → expert → e-mail
│   ├── adhoc.py             recherche ponctuelle : formulaire GitHub (SEARCH_*) → config → run sans historique
│   ├── diagnose.py          réponse brute de l'API Travelpayouts, pour le débogage
│   ├── config.py            lecture et validation de config.yaml, filtres
│   ├── airports.py          villes/pays → codes IATA, règle « BCN ou France » au départ
│   ├── models.py            Quote, Leg, Context, paires de dates, assemblage des open-jaw
│   ├── sources/             une source = un module avec NAME et collect(search, ctx)
│   │   ├── travelpayouts.py
│   │   └── google_flights.py
│   ├── storage.py           lecture et écriture CSV
│   ├── analysis.py          meilleurs prix, comparaisons, tendance
│   ├── expert.py            recommandation ACHETER / ATTENDRE / SURVEILLER
│   └── report.py            e-mail HTML et envoi SMTP
├── tests/                   pytest, données simulées, aucun appel réseau
└── .github/workflows/
    ├── daily.yml            relevé matin (e-mail) et soir (--no-email) sur config.yaml, commit de l'historique ;
    │                        lancé par le mini-PC de JARVIS (workflow_dispatch) quand la variable MINIPC_DISPATCH vaut on, sinon par cron
    └── search.yml           recherche ponctuelle, formulaire de 17 champs, sans commit
```

## Flux d'une exécution

1. `config.yaml` est validé. Une ville de départ hors France et hors Barcelone, ou une destination inconnue, arrête le programme avec un message clair.
2. Une recherche sans départ futur (`models.is_over`) est sautée (ligne INFO) ; s'il n'en reste aucune, le run s'arrête là, en succès, sans relevé, e-mail ni écriture. Pour chaque recherche restante, les sources de `sources.SOURCES` passent dans l'ordre :
   - **Travelpayouts** fait environ 3 requêtes par couple de villes et par mois : allers-retours, puis allers simples dans les deux sens pour composer les open-jaw. Les séjours sont acceptés à ±2 jours de `stay_days` (`STAY_TOLERANCE_DAYS`), car le cache contient des séjours de toutes durées. Dès que `layover_hours`, `no_airport_change` ou `max_duration_hours` est actif, ses prix sont de genre `indicatif` : stockés (calendrier de JARVIS), exclus de l'analyse. L'e-mail ne les montre que si la recherche n'a aucun prix vérifié du jour (voir 6).
   - **Google Flights** planifie ses requêtes dans la limite du budget : d'abord les 20 jours de départ les moins chers connus (dernier prix de chaque combinaison dans l'historique), chacun à chaque durée de séjour sur sa paire d'aéroports la moins chère ; puis les open-jaw autour de ces jours ; puis le calendrier, qui prend le reste du budget.
   - Une exception dans une source est capturée et affichée dans « État des sources ». Chaque relevé Google a un bilan (`models.Bilan`, une ligne « bilan » au journal) : requêtes prévues et réussies, retours vérifiés, arrêt anticipé. Il est incomplet après 5 échecs de suite, sous 80 % de réussite ou sans aucun retour vérifié : ses prix sont stockés en `indicatif` (ni meilleur prix ni courbe, chez JARVIS et trip-planner aussi) et le run échoue (`Incomplete`, ERROR, code 3) après l'e-mail, même si Travelpayouts a répondu. JARVIS relance une fois sur ce code ; sans prix Google vérifié dans la journée, la relance reprend les mêmes requêtes. `google.max_requests: 0` retire Google du run (cas de GitHub Actions, dont les IP sont bloquées).
3. On garde la moins chère par source et par combinaison, puis on l'ajoute à `data/prices.csv` (ou au fichier de `--data`, hors du dépôt pour le relevé local). Le dry-run n'écrit rien.
4. `analysis` calcule les meilleurs prix (global, par ville, par date, par durée), les écarts vs veille, 7 jours et 30 jours, la moyenne mobile, le plus bas historique, le percentile et les alertes.
5. `expert` combine ces éléments en un score :
   - la fenêtre d'achat long-courrier (6 à 2 mois, ou 8 à 4 en haute saison : Golden Week, jours fériés français calculés depuis Pâques) ;
   - l'indicateur Google ;
   - le percentile ;
   - la tendance sur 7 jours et sur l'historique Google ;
   - le seuil d'alerte.

   La confiance dépend du volume de données disponibles.

6. `report` produit le HTML, avec des styles en ligne et un graphique en barres HTML, car Gmail bloque le SVG. Il est envoyé par SMTP Gmail ; l'objet du mail porte le meilleur prix et la décision. Une recherche qui n'a que des prix indicatifs saute les étapes 4 et 5 : `report.indicative_section` liste les 5 moins chers et dit si Google est coupé (`max_requests: 0`) ou n'a donné aucun prix vérifié ; elle ne compte pas dans l'objet.

## Choix techniques

- **CSV plutôt que SQLite** : chaque commit quotidien n'ajoute que des lignes, donc git ne stocke que la différence, alors qu'une base SQLite serait réécrite entièrement à chaque commit. Le volume reste faible : quelques centaines de lignes par jour.
- **Lecture de la page Google par le projet** : fast-flights sert à construire l'URL. Son analyseur ignore les « meilleurs vols » (`payload[2]`, souvent les moins chers) et l'indicateur de prix (`payload[5]`).
- **Cookie `SOCS`** : sans lui, une IP européenne reçoit la page de consentement de Google au lieu des résultats.
- **Durée maximale filtrée après coup** : envoyée à Google, elle fait disparaître l'indicateur de prix.
- **Durée d'escale envoyée à Google et revérifiée** : le filtre `min/max_layover_minutes` garde l'indicateur de prix et s'applique aux deux trajets. Le détail des escales (`f[13]` : minutes, aéroport d'arrivée, aéroport de départ) permet de revérifier l'aller et de détecter un changement d'aéroport. Un vol avec escale(s) dont le détail manque est écarté.
- **Google Flights seul juge quand les escales ou la durée sont contrôlées** : le cache Travelpayouts ne détaille pas les escales, ne dit rien du retour, et sa durée exclut l'attente (un aller de 22 h y apparaît à 14 h 55). Ses prix ne sont donc ni vérifiables ni comparables : « indicatif », pour remplir le calendrier seulement.
- **Vols détaillés (colonne `segments`)** : JSON `{"aller": [...], "retour": [...]}`, un objet par vol (aéroports, ville, pays, heures locales, heures de France, compagnie, numéro, attente avant le vol suivant). Indices lus dans la page : `f[2][i]` = [3] départ, [6] arrivée, [8]/[20] heure et jour de départ, [10]/[21] d'arrivée, [11] minutes, [22] = [code, numéro, _, compagnie]. Heures de France : les départs autorisés (France, Barcelone) sont à l'heure de Paris, le reste se déduit des durées de vol. Le retour d'un aller-retour vient de la page « retour » : l'aller choisi est ajouté au `tfs` (champ protobuf 4 du premier trajet, `with_selected`), une requête par jour de départ et au plus un tiers du budget (`RETURN_SHARE`), meilleurs jours d'abord. Le prix devient celui de la page « retour » (billet complet) et l'indicateur Google est recalculé sur ce prix. Un CSV à l'ancien en-tête est réécrit une fois avec la colonne.
- **Calendrier** : une case par paire d'aéroports et par jour de départ, au séjour du milieu (14 j pour 13 à 15). Le calendrier natif de Google (RPC `GetCalendarGraph`, utilisé autrefois par la bibliothèque fli) exige depuis 2026 un jeton anti-robot du navigateur : il coûte donc une page par case. Les relevés se relaient sans état : le relevé n° k (2 par jour) commence à k fois sa part du budget, et la grille de 648 cases (12 paires x 54 jours) est couverte en environ 3 jours à 250 requêtes. Ces prix restent « indicatifs » tant que leur retour n'a pas été lu.
- **Deux recherches** : « dates voulues » (départ et retour fixes, en pause) et « flexible » (départ du lundi au samedi sur ~2 mois, séjour de 13 à 15 jours), avec les mêmes règles d'escales, héritées de `defaults` dans `config.yaml`. Le budget Google (`max_requests`) est partagé entre les recherches : la flexible couvre ses nombreuses dates par le calendrier tournant, sur plusieurs jours. Ce qu'une recherche n'utilise pas passe à la suivante (la recherche à dates fixes, placée en premier, en laisse beaucoup). Chaque recherche garde une requête par jour de départ, au plus 20 et un tiers de son budget, pour vérifier le retour : un prix dont le retour n'a pas été vu reste « indicatif ».
- **Recherche ponctuelle sans historique** : `run(keep_history=False)` ne lit ni n'écrit `data/`, pour ne pas mélanger des recherches différentes dans les tendances. Les champs du formulaire passent par des variables d'environnement, jamais interpolés dans le script du workflow (risque d'injection), puis par la même validation que `config.yaml`. Quand `GITHUB_ACTIONS=true`, `adhoc` met `google.max_requests` à 0 (IP bloquées) et l'e-mail l'annonce en tête ; en local, Google est interrogé.
- **Identifiants Gmail nettoyés** : espaces et retours à la ligne sont retirés du mot de passe d'application, car Google l'affiche en 4 groupes. Un refus d'authentification donne un message clair.
- **Open-jaw composés de deux allers simples** : Google charge les résultats multi-destinations en différé, ils ne sont donc pas dans la page.
- **Prix toujours par personne** : Google renvoie le total pour tous les passagers, Travelpayouts un prix par personne.
- **Sources injectables** (`fetch`, `get`, `sleep`, `sources`) : les tests tournent sans réseau et sans attente.
- **Jeton d'écriture limité au commit** : les deux workflows font le checkout avec `persist-credentials: false`, donc le jeton GitHub n'est pas écrit dans `.git/config` pendant l'installation des paquets, les tests et le relevé. Dans `daily.yml`, le job `track` (pip, tests, relevé) est en `contents: read` et passe `prices.csv` en artefact au job `historique`, seul en `contents: write`, qui n'exécute ni pip ni code du projet et ne commite que ce fichier. Raison : le mini-PC exécute `main` automatiquement (plan 23 T5 de JARVIS), une dépendance compromise ne doit pas pouvoir y pousser.
- **Dépendances épinglées** : `primp` et `selectolax` (lecture de la page Google) et `protobuf` (module `flights_pb2` de fast-flights) sont utilisés directement, donc épinglés dans `requirements.txt` au lieu de suivre les versions que fast-flights tire.

## Diagnostic Travelpayouts

`python -m tracker.diagnose`, ou le workflow lancé à la main avec `diagnostic` coché, affiche la réponse brute de l'API pour deux requêtes témoins, sans afficher le token. Vérifié le 3 octobre 2026 : les champs utilisés par le code correspondent à la réponse réelle. `v2/prices/latest` ne renvoyait rien pour l'an dernier (le cache ne conserve les prix que 2 à 7 jours) : cet historique a été retiré le 2026-12-09.
