# Flight Price Tracker

Suivi quotidien des prix de billets d'avion aller-retour, avec conseil d'achat, **100 % gratuit**.

Chaque matin, GitHub Actions :

1. relève les prix sur Aviasales / Travelpayouts (Google Flights bloque les IP de GitHub Actions depuis le 16/12/2026 : il est coupé dans `config.yaml` et relevé en local, voir « Relevé local ») ;
2. les ajoute à l'historique `data/prices.csv`, commité dans le dépôt ;
3. calcule la tendance (veille, 7 jours, 30 jours, moyenne mobile, plus bas historique, percentile) ;
4. donne une recommandation **ACHETER / ATTENDRE / SURVEILLER**, avec un niveau de confiance et une fenêtre d'achat estimée ;
5. t'envoie un récapitulatif HTML par e-mail.

Suivi configuré : voyage au Japon à deux, séjour de 13 à 15 jours, départ du lundi au samedi entre le 5 avril et le 5 juin 2027 (la recherche à dates fixes du 5 au 22 mai est en pause), au départ de Barcelone, Paris ou Marseille, vers Tokyo (NRT, HND) ou Osaka (KIX), une valise en soute par personne. 2 escales au maximum, chacune de 2 à 6 h et sans changer d'aéroport.

Un second workflow, **Recherche ponctuelle**, lance une recherche unique sur n'importe quelle destination, avec des critères saisis dans un formulaire.

## Sources de prix

| Source | Coût | Ce qu'elle apporte |
| --- | --- | --- |
| Google Flights, via [fast-flights](https://github.com/AWeirdDev/fast-flights) | gratuit, sans clé | prix actuels, indicateur « bas / habituel / élevé », environ 60 jours d'historique par trajet |
| [Aviasales / Travelpayouts Data API](https://www.travelpayouts.com/) | token gratuit | tout un mois en une requête (prix du cache des recherches des utilisateurs) |

Sources écartées :

- **Skyscanner** : API réservée aux partenaires.
- **Amadeus Self-Service** : fermé depuis juillet 2026.
- **SerpApi, Ignav…** : payants au-delà d'un quota.

Si une source tombe en panne, les autres continuent, et l'e-mail le signale dans « État des sources ».

## Installation locale

Il faut Python 3.12.

```bash
python -m venv .venv
source .venv/bin/activate      # Windows : .venv\Scripts\activate
pip install -r requirements.txt
python -m pytest -q            # tests sur données simulées
python -m tracker --dry-run    # génère out/email.html sans l'envoyer
```

**Relevé local** (mini-PC de JARVIS) : `python -m tracker --config ma-config.yaml --data ~/.jarvis/vols.csv --no-email` écrit l'historique dans un fichier hors du dépôt, avec une config où `max_requests` est au-dessus de 0. Chaque relevé Google écrit une ligne « bilan » dans le journal (requêtes réussies et prévues, retours vérifiés, arrêt anticipé). S'il est incomplet (arrêt après 5 échecs de suite, moins de 80 % de réussite ou aucun retour vérifié), ses prix sont gardés comme indicatifs (calendrier seulement), le journal porte une ligne ERROR et le programme sort en code 3.

Le **dry-run** interroge les vraies sources mais n'envoie rien et ne touche pas à l'historique. Ouvre `out/email.html` dans un navigateur pour voir le résultat. Sans token Travelpayouts, cette source apparaît en échec et Google Flights fonctionne seul.

Pour un essai local avec les vrais identifiants, renseigne les variables de `.env.example` dans ton terminal. Le fichier `.env` est ignoré par git.

## Créer le token Travelpayouts (gratuit)

1. Crée un compte sur [travelpayouts.com](https://www.travelpayouts.com/).
2. Rejoins le programme **Aviasales**, sans frais.
3. Dans ton **Profil**, onglet **API token**, copie le token ([aide Travelpayouts](https://support.travelpayouts.com/hc/en-us/articles/13024069738386-Where-to-find-API-token)). N'utilise « Update token » que si le token a fuité : l'ancien cesse aussitôt de fonctionner.

## Créer le mot de passe d'application Gmail

1. Active la [validation en deux étapes](https://myaccount.google.com/signinoptions/twosv) de ton compte Google.
2. Va sur [Mots de passe des applications](https://myaccount.google.com/apppasswords), crée-en un nommé « Flight tracker », puis copie les 16 caractères.

Ce n'est pas ton mot de passe Gmail : il ne sert qu'à envoyer des e-mails, et tu peux le révoquer à tout moment.

## Configurer les secrets GitHub

Dans le dépôt : **Settings → Secrets and variables → Actions → New repository secret**.

| Secret | Valeur |
| --- | --- |
| `TRAVELPAYOUTS_TOKEN` | le token Travelpayouts |
| `GMAIL_USER` | l'adresse Gmail qui envoie |
| `GMAIL_APP_PASSWORD` | le mot de passe d'application |
| `MAIL_TO` | le ou les destinataires, séparés par des virgules |

Les destinataires sont dans un secret, et non dans `config.yaml`, parce que le dépôt est public.

## Changer de trajet ou de dates

Tout se règle dans [`config.yaml`](config.yaml), sans toucher au code.

- `origins` : villes ou codes IATA. Seuls Barcelone et les aéroports en France sont acceptés ; `Paris` donne CDG et ORY. Toute autre ville est refusée avec un message clair.
- `destination` : une ville (`Tokyo`), un pays (`Japon`) ou un code IATA. Pour un pays, tous ses aéroports internationaux sont essayés, y compris en open-jaw (par exemple arrivée à Tokyo, retour depuis Osaka). Le retour peut se faire vers n'importe quelle ville de départ. Pour un pays absent de la table, ajoute `destination_airports: [CODE, ...]`.
- `depart_from` / `depart_to`, plus `stay_days` (par exemple `[13, 14, 15]`) ou une `return_date` fixe. `depart_weekdays` (par exemple `[lundi, samedi]`) limite les jours de départ ; `no_return_weekdays` écarte des jours de retour.
- `passengers`, `cabin`, `currency`, `max_stops`, `max_duration_hours`, `checked_bag`, `excluded_airlines`, `alert_below`.
- `layover_hours: [3, 6]` : durée de chaque escale, en heures. `no_airport_change: true` : arrivée et départ de l'escale dans le même aéroport. Ces deux critères sont envoyés à Google, puis revérifiés sur l'aller et sur le retour détaillé. Les prix Travelpayouts sont alors marqués « indicatif » (comme avec `max_duration_hours`) : stockés pour le calendrier de JARVIS, jamais retenus comme meilleur prix, car son cache ne détaille pas les escales et sa durée exclut l'attente. Si une recherche n'a que des prix indicatifs, l'e-mail liste les 5 moins chers, marqués « indicatif, escales non vérifiées », sans conseil d'achat.
- `google: {max_requests: 0}` coupe Google Flights (cas de `config.yaml` sur GitHub Actions).
- Une recherche sans départ futur (dernier départ aujourd'hui ou passé) est sautée, avec une ligne INFO au journal. S'il n'en reste aucune, le run réussit sans relevé ni e-mail ; cela vaut aussi pour la recherche ponctuelle (une date passée saisie dans le formulaire ne donne donc pas d'e-mail).
- `paused: true` : la recherche reste dans `config.yaml` mais n'est plus relevée. 3 recherches actives au plus (le budget Google est partagé entre elles).
- Pour suivre plusieurs recherches en parallèle, ajoute des entrées sous `searches`. Le budget Google se partage entre elles.

## Lancer manuellement

Deux workflows, dans l'onglet **Actions** :

- **Suivi quotidien (config.yaml)** : la recherche de `config.yaml`, lancée chaque matin (avec e-mail) et chaque soir (historique seul, autres dates), ou à la main avec **Run workflow**.
  - Coche « Générer l'e-mail sans l'envoyer » pour un dry-run : l'e-mail est alors téléchargeable dans les artefacts du run.
  - Coche « Afficher dans les logs la réponse brute de l'API Travelpayouts » pour un diagnostic. Le token n'est jamais affiché.
- **Recherche ponctuelle** : un formulaire où tu saisis la destination, les villes de départ, les dates (période de départ, plus une date de retour fixe ou des durées de séjour), les passagers, la classe, les escales (nombre, durée min et max, sans changement d'aéroport), le bagage en soute, la durée max, les compagnies exclues et le seuil d'alerte.
  - Le run envoie l'e-mail, sans toucher à l'historique ni à `config.yaml`.
  - La règle « départ de Barcelone ou de France » s'applique aussi.
  - **Sur GitHub, Google Flights n'est pas interrogé** (ses IP sont bloquées), et l'e-mail le dit. Seul le cache Travelpayouts répond : classe économique seulement, bagage en soute non compris, escales non vérifiées (prix « indicatifs » dès qu'une règle d'escales ou de durée est active). En local, `python -m tracker.adhoc` interroge aussi Google (critères dans les variables `SEARCH_*`).

Le cron tourne à 6 h 17 UTC (hors heure pile, créneau le plus chargé où GitHub saute parfois des runs), soit 8 h 17 à Paris l'été et 7 h 17 l'hiver. GitHub n'exécute les crons que sur la **branche par défaut** du dépôt, et souvent avec 1 à 6 h de retard. Avec la variable de dépôt `MINIPC_DISPATCH` à `on` (Settings → Secrets and variables → Actions → Variables), les crons sont sautés : le mini-PC de JARVIS lance le relevé à 7 h 17 et 18 h 47 (`workflow_dispatch`, `no_email` le soir). Effacer la variable rétablit les crons.

## Limites, en toute transparence

- **Google Flights n'a pas d'API officielle.** fast-flights lit la page publique, qui peut changer ou bloquer les requêtes. Le projet s'arrête alors proprement après 5 échecs de suite et l'e-mail le signale. Pour rester discret, chaque relevé fait au plus `max_requests` requêtes (250), avec 2 à 5 s de pause entre chaque ; le relevé du soir saute les combinaisons déjà vérifiées le matin.
- **Les open-jaw sont composés de deux allers simples**, soit deux billets séparés : Google ne fournit pas les résultats multi-destinations dans sa page, et Travelpayouts ne les a pas en cache. Un vrai billet open-jaw peut coûter moins cher.
- **Tout n'est pas interrogé chaque jour** : il y a plus de 2 000 combinaisons. Chaque relevé vérifie d'abord les 20 jours de départ les moins chers connus, à chaque durée, puis avance dans le calendrier (chaque paire d'aéroports à chaque jour, séjour du milieu) : la grille entière est couverte en environ 3 jours.
- **Pour un aller-retour Google**, la compagnie, les escales et la durée affichées sont celles de l'aller. Le retour n'est détaillé (colonne `segments`) que pour le meilleur aller-retour de chaque jour de départ : une requête de plus par jour de départ, au plus un tiers du budget.
- **Travelpayouts sert des prix en cache**, qui peuvent dater de quelques jours. Sa base ne couvre que la classe économique. Comme le cache contient des séjours de toutes durées, il accepte un écart de ±2 jours par rapport à `stay_days`, et l'e-mail affiche la durée réelle.
- **Pas d'historique de l'an dernier** : le cache Travelpayouts ne garde que les prix récents de départs futurs (la demande pour l'an passé revenait toujours vide, retirée le 2026-12-09) et je n'ai pas trouvé de jeu de données public et gratuit fiable pour l'Europe → Asie. La recommandation s'appuie sur l'historique de prix de Google, nos relevés et les règles générales du secteur.
- **Les règles de la recommandation sont un barème simple** : achat long-courrier 6 à 2 mois avant le départ, 8 à 4 mois en haute saison (Golden Week, ponts français). Elles se basent aussi sur la position du prix et la tendance. La confiance augmente avec les jours d'historique accumulés.
