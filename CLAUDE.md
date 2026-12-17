# CLAUDE.md — projet Moxi

Contexte pour Claude. Documentation utilisateur : `README.md`.

## But

L'utilisateur (francophone, réponds en français) veut savoir quels decks **Commander** il peut
monter avec sa collection Magic, en particulier avec des commandants qu'il **n'a pas encore** :
le commandant peut s'acheter, les 99 doivent venir surtout de sa collection.

## Organisation

- `moxi.py` : un seul fichier Python, **bibliothèque standard uniquement** (pas de pip).
  Sous-commandes `collect`, `next`, `rescore`, `rank`, `deck`, `tag`, `serve`.
- `index.html` : app web en un seul fichier, JS vanilla, sans build ni dépendance. Lit `data/` via `fetch`.
  Filtres et tri dans l'adresse (`#/?colors=RW&maxBk=3`). Images en lien direct
  `cards.scryfall.io/<version>/front/<a>/<b>/<id>.jpg` (pas l'API : limite ~10 req/s, la vue Images en
  charge ~280 d'un coup), repli sur l'API si l'image est introuvable. Tests sans navigateur possibles
  avec jsdom (vraies données, clics simulés).
- `whiteBox.csv` : collection (export ManaBox, ~2 560 cartes, impressions FR, prix EUR).
- `decks/` : exports ManaBox des decks montés (`.csv` ou `.txt`) ; nom de fichier = nom du deck.
- `data/` (sortie, régénérable) et `cache/` (EDHREC + Scryfall, 7 jours).
- `tags.json` : étiquettes de l'utilisateur (favori / a-tester / monte / rejete). **Donnée utilisateur,
  ne jamais supprimer ni régénérer.** Écrite par `moxi.py tag` et par l'app via `POST /api/tags` (serve).

## Dépôt

- GitHub : `git@github.com:aljko/moxi.git` (public), branche `main`, push en SSH.
- Choix de l'utilisateur (2026-12-15) : **code seulement**. `whiteBox.csv` / `*.csv`, `tags.json`,
  le contenu de `decks/`, `data/` et `cache/` sont dans `.gitignore` et ne doivent jamais être poussés.

## Décisions de conception

- Les données sont faites pour être **réutilisées par une app web** : JSON, `index.json` (résumé)
  + un fichier par commandant. Si tu changes un champ, mets à jour `index.html` ET la section
  « Format des données » du README.
- `collect` traite les commandants **dans l'ordre de popularité EDHREC** et sauvegarde après
  chaque commandant (écriture atomique) → reprise possible. Les commandants déjà enregistrés ne sont
  jamais supprimés ; `--force` les recalcule tous.
- `rescore` doit rester **hors ligne** (caches seulement) : c'est l'outil après un nouvel export.
- Sources de `collect` : top N par popularité + `--owned` (légendaires de la collection, détectés via
  Scryfall `cmd`) + `--colors` (pages couleur, 100 chacune) + `--theme` (pages `tags/<thème>`), puis
  tout ce qui est déjà dans l'index (rafraîchi si `generated` > `--max-age`). Rangs recalculés à chaque
  fois depuis le classement global (pages couleur en cache incluses) ; hors classement → `null`.
- `next N` : les N premiers commandants du classement global absents de l'index (pages couleur téléchargées).
- Pages EDHREC inexistantes (4xx) mémorisées dans le cache (`{"_missing": true}`), pas de retry ;
  redirections aussi (`{"_redirect": "commanders/boros"}`), sinon le classement hors ligne était incomplet.
- Le rang affiché est `edhrec_rank` (officiel, page du commandant) ; `rank` = ordre interne de `collect`.
- Verrou `data/.lock` (fcntl) pour toute écriture de `data/` : collect, rescore, deck.
- `rescore` conserve `generated` (date des données EDHREC) : il ne doit pas rendre « frais » des données vieilles.
- Note « constructible » : `build_score()` (Python) et `buildScore()` (index.html) doivent rester
  **identiques** (testé : 0 différence), y compris la pénalité de fiabilité (log10(decks)/log10(1000),
  force 0.5) ajoutée car les commandants peu joués (souvent ceux de `--owned`) avaient des notes flatteuses. Calculée à l'affichage, pas stockée, car les poids sont des préférences.
- Couverture = somme des % d'utilisation des **sorts** possédés / somme des sorts (pondérée).
  Cœur = les 30 sorts les plus joués (`--core-size`, drapeau `core` par carte ; décision 2026-12-17 : le seuil
  ≥ 30 % ne retenait que 8 sorts pour Garth One-Eye → coût 3 €). Coût = sorts du cœur manquants + commandant si non possédé.
  Prix = impression papier la moins chère (`cache/cheapest.json`, bulk Scryfall default_cards, 7 jours ; prix le plus bas
  ignoré s'il vaut < 1/4 du suivant). `rescore` hors ligne utilise ce fichier sans le retélécharger.
  Terrains exclus (décision 2026-12-15 : interchangeables, gonflaient couverture et coût) → résumés par
  `Pool.mana_base()` : terrains non basiques possédés/libres dans l'identité couleur (Scryfall
  `land`, `basic`, `produced`, `ci` dans le cache). Terrain détecté via Scryfall (repli : catégorie EDHREC).
- Decks montés : on **marque** les cartes (`in_decks`, `qty_free`) au lieu de les retirer ;
  la « couverture libre » ne compte que les exemplaires disponibles.
- Correspondance des noms via `norm()` : face avant des cartes recto-verso, minuscules, sans accents.
- Rester poli avec EDHREC/Scryfall : pauses entre requêtes, cache, User-Agent générique
  (aucune info personnelle dans les requêtes).

## Préférences de l'utilisateur

- Il aime **valider avant que je code** : quand il dit « attends », ne rien lancer ni modifier ;
  proposer d'abord (schéma, plan), coder sur « vas-y ».
- Interface et messages en français.
- Tables casual : il trouve certains decks « trop toxiques » (ex. Toxrill) → bracket et salt comptent.

## Collection et decks (au 2026-12-15)

- Decks **gardés** (exports dans `decks/`, 2026-12-15) : **Ragost** (RW), **Sméagol** (BG),
  **The Wise Mothman** (precon Fallout, ses cartes ne sont pas dans `whiteBox.csv`).
- Decks **à recycler** (cartes considérées libres) : Kinnan, Jodah, Ms. Bumbleflower.
- Les exports ManaBox ont une section `// MAYBEBOARD` : elle est ignorée (hors deck). Le commandant est
  la section `// COMMANDER`, terminée par une ligne vide (pas d'en-tête « deck » après). `built_deck` =
  deck dont c'est LE commandant (avant : toute légendaire présente dans un deck était marquée, bug corrigé).
  Les commandants des decks sont toujours inclus par collect/next/rescore.
- Aucun commandant rejeté (choix du 2026-12-16 : Toxrill retiré des « rejete »). Nadu est banni en Commander.
- `tags.json` : Ragost, Sméagol, The Wise Mothman = monte ; Ragost = favori aussi. Aucun « rejete ».
- Pistes retenues : Jor Kadeen (RW équipements, 48 équipements possédés), Jan Jansen, Frodo Sauron's Bane, Gluntch,
  Samwise Gamgee.

## Idées pas encore faites

Brouillon de deck automatique (99 cartes équilibrées, export), liste d'achats regroupée entre
plusieurs decks, page par carte (dans quels commandants elle sert / cartes inutilisées),
impressions FR (Scryfall ID du CSV).

## Vérifier un changement

```bash
python3 moxi.py collect --top 7 && python3 moxi.py rescore && python3 moxi.py rank
python3 moxi.py deck ragost | head
# JS : extraire le <script> de index.html et lancer `node --check`
python3 moxi.py serve --no-open --port 8799   # puis curl / et /data/index.json
```
Pas de navigateur dans cet environnement : l'affichage de l'app n'est pas vérifiable visuellement,
le dire à l'utilisateur.
