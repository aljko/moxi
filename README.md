# Moxi — decks Commander constructibles avec ma collection

Moxi compare ta collection Magic (export **ManaBox**) aux decks types des commandants
populaires sur **EDHREC**, et répond à : *quels decks je peux monter avec ce que j'ai,
et combien coûte ce qui manque ?*

- `moxi.py` — l'outil en ligne de commande (collecte, recalcul, lecture, serveur web)
- `index.html` — l'app web qui lit les données
- Python 3 uniquement, aucune dépendance à installer

## Démarrage rapide

```bash
# 1. Exporter la collection depuis ManaBox en CSV → whiteBox.csv (à la racine)
# 2. (facultatif) Exporter ses decks montés depuis ManaBox → dossier decks/
# 3. Récupérer les données des 300 commandants les plus joués
python3 moxi.py collect --top 300
# 4. Ouvrir l'app web
python3 moxi.py serve            # → http://127.0.0.1:8765
```

## Fichiers

| Chemin | Rôle |
|---|---|
| `whiteBox.csv` | collection, export CSV ManaBox (colonnes `Name`, `Quantity`, `Scryfall ID`…) |
| `decks/*.csv`, `decks/*.txt` | decks déjà montés (exports ManaBox). Nom du fichier = nom du deck. Le commandant est lu dans la section `// COMMANDER` des exports texte, et toujours suivi par `collect`, `next` et `rescore` |
| `tags.json` | mes étiquettes (favori, à tester, monté, rejeté) — **à garder**, ce n'est pas régénérable |
| `data/index.json` | résumé de tous les commandants analysés (lu par l'app) |
| `data/commanders/<slug>.json` | détail carte par carte d'un commandant |
| `cache/edhrec/` | pages EDHREC brutes (valables 7 jours) |
| `cache/scryfall.json` | prix et Game Changers par carte (valables 7 jours) |
| `cache/cheapest.json` | prix de l'impression la moins chère de chaque carte (fichier groupé Scryfall, ~56 Mo téléchargés une fois par semaine par `collect`, `deck` ou `rescore --prices`) |

`data/` et `cache/` sont régénérables : on peut les supprimer sans risque (pas `tags.json`).

## Commandes

Options globales (à placer **avant** la commande) :

| Option | Effet |
|---|---|
| `--collection FICHIER` | autre export de collection (défaut `whiteBox.csv`) |
| `--decks-dir DOSSIER` | dossier des decks montés (défaut `decks/`) |
| `--deck FICHIER` | ajouter un deck monté hors du dossier (répétable) |
| `--max-age JOURS` | durée des caches (défaut 7) |
| `--refresh` | retélécharger EDHREC même si le cache est valide |
| `--core-size 30` | taille du « cœur » d'un deck : les N sorts les plus joués avec le commandant (défaut 30) |
| `--core 0.30` | seuil d'utilisation des « terrains du cœur » (information, hors note ; défaut 30 %) |

### `collect` — télécharger et enregistrer

```bash
python3 moxi.py collect --top 100     # les 100 commandants les plus joués (défaut)
python3 moxi.py collect --top 300     # au-delà de 100, ajoute les pages par couleur d'EDHREC
python3 moxi.py collect --owned       # + tous les commandants possibles de MA collection
python3 moxi.py collect --colors RW   # + les 100 commandants EDHREC de ces couleurs exactes (répétable)
python3 moxi.py collect --theme food  # + les commandants d'un thème EDHREC (répétable)
python3 moxi.py collect --theme food/boros   # thème restreint à une guilde / un clan
python3 moxi.py collect --force       # tout recalculer
```

Les commandants peu populaires mais adaptés à ta collection ne sont pas dans le top :
`--owned`, `--colors` et `--theme` servent à les trouver (Ragost n'est que 85ᵉ).
Les thèmes sont ceux d'EDHREC (`food`, `equipment`, `tokens`, `lifegain`, `artifacts`, `the-ring`…),
visibles sur la page d'un commandant dans l'app.

À chaque lancement, `collect` :
- traite les nouveaux commandants **dans l'ordre de popularité** et enregistre chacun dès qu'il est
  fini : on peut interrompre (Ctrl+C) et relancer, ça reprend où ça s'était arrêté ;
- **rafraîchit** automatiquement les commandants déjà enregistrés dont les données ont plus de
  7 jours (`--max-age`), y compris ceux venus de `--owned`, `--theme`… ;
- **met à jour les rangs** de tout le monde ; un commandant sorti du classement passe à « – » ;
- ne relance pas inutilement EDHREC pour un commandant sans page (mémorisé dans le cache).

Un **verrou** empêche deux commandes d'écrire les données en même temps (`collect`, `rescore`,
`deck`) : la seconde s'arrête avec un message.
Une barre de progression indique l'avancement, le temps restant estimé et le commandant en cours.
Avec `-v` / `--verbose`, le résultat de chaque commandant s'affiche en plus au-dessus de la barre
(couverture, possédées, bracket, coût).

### `next` — scanner la suite du classement

```bash
python3 moxi.py next          # les 100 commandants suivants pas encore scannés (ex. n°301 à 400)
python3 moxi.py next 250      # les 250 suivants
python3 moxi.py next 50 -v    # avec le résultat de chaque commandant
```

Reprend automatiquement après le dernier commandant scanné dans l'ordre de popularité EDHREC
(environ 2 700 commandants connus via les pages par couleur). À relancer autant de fois que voulu.

### `rescore` — après une mise à jour de la collection ou des decks

```bash
python3 moxi.py rescore               # hors ligne, quelques secondes
python3 moxi.py rescore --prices      # idem + rafraîchit les prix périmés
```

### `rank` — classement dans le terminal

```bash
python3 moxi.py rank                                   # par note « constructible » (défaut)
python3 moxi.py rank --weights 70,20,10,0              # mes propres poids : couverture,coût,bracket,salt
python3 moxi.py rank --cost-ref 150                    # 150 € = note « coût » nulle (défaut 300)
python3 moxi.py rank --min-decks 200                   # ignorer les commandants trop peu joués
python3 moxi.py rank --reliability 0                   # sans pénalité « peu de decks » (1 = maximale)
python3 moxi.py rank --tag favori                      # seulement mes favoris
python3 moxi.py rank --show-rejected                   # les « rejeté » sont masqués par défaut
python3 moxi.py rank --colors RW                       # identité exacte (W U B R G, ou C)
python3 moxi.py rank --not-owned --not-built           # commandants que je n'ai pas / pas encore montés
python3 moxi.py rank --max-bracket 3 --max-cost 100    # casual et pas cher
python3 moxi.py rank --min-bracket 3 --max-bracket 4   # decks optimisés à forts
python3 moxi.py rank --sort edhrec_rank                # aussi : coverage_pct, total_cost_eur, coverage_free_pct, owned, core_owned, salt, rank…
python3 moxi.py rank --skip "Jodah, the Unifier"
```

### `deck` — détail d'un commandant

```bash
python3 moxi.py deck ragost                     # nom partiel accepté s'il est déjà dans les données
python3 moxi.py deck "Ragost, Deft Gastronaut"  # nom complet : calculé et ajouté aux données s'il est absent
python3 moxi.py deck ragost --missing-threshold 40   # manquantes jouées dans ≥ 40 % des decks
python3 moxi.py deck ragost --export ragost.txt      # mes cartes, au format liste (à importer dans ManaBox/Moxfield)
python3 moxi.py deck ragost --update                 # forcer le recalcul
```

### `tag` — mes étiquettes

```bash
python3 moxi.py tag "Toxrill, the Corrosive" rejete    # nom complet, ou partiel s'il est déjà dans les données
python3 moxi.py tag ragost favori a-tester             # plusieurs à la fois
python3 moxi.py tag ragost a-tester --remove
python3 moxi.py tag ragost --clear
python3 moxi.py tag                                    # liste tout
```

Étiquettes : `favori`, `a-tester`, `monte`, `rejete`. Elles sont dans `tags.json`, partagé avec
l'app web (qui peut aussi les modifier). `rejete` masque le commandant partout par défaut ;
`monte` est masqué avec « masquer mes decks montés » / `--not-built`.

### `serve` — l'app web

```bash
python3 moxi.py serve [--port 8765] [--no-open]
```

L'app lit `data/` via `fetch`, il faut donc passer par ce serveur (ouvrir `index.html`
directement depuis le disque ne marche pas). Le serveur enregistre aussi les étiquettes modifiées
dans l'app (`POST /api/tags` → `tags.json`) ; avec un autre serveur, elles restent dans le navigateur.

## L'app web

**Liste des commandants**
- **Barre de recherche** (raccourci `/`) et **symboles de mana** cliquables pour filtrer par couleurs
  (« exactes » = exactement ces couleurs, sinon au moins ces couleurs).
- **Sélections prêtes à l'emploi** : Tous, ★ Favoris, Mes decks, Casual pas cher (bracket ≤ 3, ≤ 50 €,
  sans mes decks), Moins de 50 €, À découvrir (commandants que je n'ai pas, ≥ 200 decks).
- **☰ Filtres** : commandant possédé ou non, mes decks montés (afficher / masquer / seulement eux),
  bracket min–max, coût max, decks EDHREC min, étiquette, couverture « libre », rejetés.
- **Filtres actifs** affichés en étiquettes, retirables d'un clic (×), et bouton « Réinitialiser ».
- **Les filtres et le tri sont dans l'adresse** (`#/?colors=RW&maxBk=3…`) : conservés au rechargement,
  et une vue peut être mise en favori dans le navigateur.
- **⚙ Note** : poids de la note « constructible » (couverture, coût, bracket, salt, pénalité « peu de decks »,
  coût de référence), conservés dans le navigateur.
- **▦ Colonnes** : par défaut Note, Commandant (avec miniature de l'illustration), Couleurs, Couverture,
  Coût, Bracket ; Rang EDHREC, Possédées, Cœur, Terrains, Salt et Decks EDHREC en option.
  Infobulle sur chaque en-tête. Tri par clic sur l'en-tête.
- **★** à gauche de la note : ajoute / retire un favori sans ouvrir la page.
- **☰ Tableau / ▦ Grille** : la grille montre chaque commandant en carte illustrée (note, couleurs,
  couverture, coût, bracket), avec un menu de tri. Le choix est gardé dans le navigateur.
- Affichage par 100 lignes (« Afficher 100 de plus », « Tout afficher »).
- Survol d'un nom : image de la carte. Clic : page du commandant.

**Mode discret** (bouton « 👁 Discret » en haut à droite, ou touche `D`) : les images (miniatures,
illustrations, cartes) sont remplacées par des cases grises de même taille, donc la mise en page ne bouge pas ;
pas d'aperçu au survol ; lettres W U B R G à la place des symboles de mana ; mêmes couleurs que le mode normal ;
onglet renommé « Rapport — tableau de bord ». Gardé au rechargement.

**Page d'un commandant**
- **Bandeau** avec l'illustration, la carte, le rang EDHREC, le salt, la possession, le deck monté, les thèmes,
  les boutons d'étiquettes (★ favori, à tester, monté, rejeté) et les actions (copier mes cartes,
  copier les manquantes, EDHREC ↗). `Échap` revient à la liste avec ses filtres.
- **🛒 Liste d'achat** (panneau latéral, total affiché sur le bouton) : cartes manquantes à cocher,
  groupées en commandant / sorts du cœur / terrains du cœur / autres. Par défaut : commandant (si non possédé)
  + sorts du cœur manquants, soit le « Coût » de la liste. Total en direct, cartes sans prix signalées,
  lien Cardmarket par carte, « Copier la liste » (format `1 Nom`, importable en liste de souhaits Cardmarket),
  « Revenir au cœur », « Tout décocher ». Sélection gardée par commandant dans le navigateur. `Échap` ferme.
- **Tuiles colorées** (vert / orange / rouge) : note, couverture, cœur, coût, terrains, bracket
  (avec la répartition des decks), Game Changers.
- **Cartes** en **liste** ou en **images** (les manquantes en gris, avec leur prix ; ✓ possédée,
  ▣ prise par un deck), par catégorie dans l'ordre d'EDHREC, **catégories repliables**.
  - ● possédée et libre · ◐ possédée mais tous les exemplaires sont dans des decks · ○ manquante
  - % d'utilisation avec ce commandant, prix Cardmarket, synergie, badge **GC** (Game Changer).
- Filtres : Toutes / Possédées / Libres / Dans mes decks / Manquantes, utilisation minimum,
  tri (utilisation, synergie, prix, nom), sans Game Changers.

## Comment lire les chiffres

| Indicateur | Définition |
|---|---|
| **% d'utilisation** (`usage_pct`) | part des decks de ce commandant qui jouent la carte (`decks_with_card / decks_possible`) |
| **Couverture** (`coverage_pct`) | part des **sorts** conseillés que je possède, **pondérée par leur % d'utilisation** : avoir Sol Ring (90 %) compte bien plus qu'une carte à 5 %. Les terrains sont exclus (interchangeables) ; `coverage_all_pct` = ancienne valeur, terrains compris |
| **Couverture libre** (`coverage_free_pct`) | idem, en ne comptant que les cartes dont il reste un exemplaire hors des decks montés |
| **Cœur** (`core`, `core_owned`) | les **30 sorts les plus joués** avec ce commandant (`--core-size`) : combien j'en ai / combien il y en a. Avant : « joués dans ≥ 30 % des decks », qui ne retenait que 8 sorts pour les commandants aux listes éparpillées (Garth One-Eye : coût de 3 € au lieu de ~180 €) |
| **Coût** (`total_cost_eur`) | prix (**impression la moins chère**) des **sorts** du cœur manquants + prix du commandant si je ne l'ai pas. Les cartes sans prix sont comptées à 0 (`missing_core_unpriced`). Les terrains joués dans ≥ 30 % des decks et manquants sont à part (`missing_core_lands_cost_eur`, hors note) |
| **Terrains** (`lands_free`, `lands_fixing_free`) | base de mana : mes terrains non basiques **libres** jouables dans les couleurs du commandant (identité couleur incluse, produit au moins une de ses couleurs), **conseillés ou non** ; entre parenthèses ceux qui produisent ≥ 2 de ses couleurs. Aussi : `lands_owned`, `lands_recommended`, `lands_recommended_owned` |
| **Bracket** | bracket médian des decks EDHREC : 1–2 casual, 3 optimisé, 4 fort, 5 cEDH |
| **Salt** | score EDHREC de « à quel point ça énerve la table », de 0 à 4 |
| **Note** (`score`, calculée à l'affichage) | note « constructible » sur 100 = moyenne pondérée de 4 sous-notes : couverture (pleine à 60 %), coût (1 à 0 €, 0 au-delà de 300 €), bracket (1–2 → 1, 3 → 0,7, 4 → 0,3, 5 → 0), salt (1 à 0, 0 à partir de 3). Poids par défaut 50 / 25 / 15 / 10. Utilise la couverture « libre ». Puis **réduite pour les commandants peu joués** (listes EDHREC peu fiables) : × (1 − 0,5 × (1 − fiabilité)), fiabilité = log(decks) / log(1000), plafonnée à 1 → environ −7 % à 400 decks, −17 % à 100, −26 % à 25 |
| **Rang EDHREC** (`edhrec_rank`) | rang de popularité officiel du commandant sur EDHREC (1 = le plus joué). `rank` est l'ordre interne utilisé par `collect` |
| **Synergie** | à quel point la carte est plus jouée avec ce commandant que dans les autres decks des mêmes couleurs |

À savoir :
- Les commandants très populaires ont des listes génériques et longues (250–300 cartes) :
  une couverture de 20–25 % y est normale. Les bons candidats sont ceux qui dépassent 40 %.
- Les prix sont ceux de **l'impression papier la moins chère** (prix Cardmarket de Scryfall), hors éditions de
  collection, jetons et cartes numériques. Si le prix le plus bas vaut moins du quart du suivant, il est jugé
  aberrant et ignoré (ex. Wheel of Fortune « Summer Magic » à 0,02 €).
- Les terrains de base sont ignorés partout ; les autres terrains ne comptent que dans « Terrains ».
- Le premier `rescore` / `collect` après une mise à jour peut compléter le cache Scryfall (quelques minutes, une fois).

## Format des données (pour réutiliser dans une autre app)

`data/index.json`
```json
{
  "generated": "2026-12-15T14:25:29Z",
  "collection": { "file": "whiteBox.csv", "cards": 2558, "decks": { "Jodah": 100 } },
  "core_threshold_pct": 30, "core_size": 30,
  "source": "EDHREC + Scryfall (prix Cardmarket en €)",
  "commanders": [ {
    "rank": 85, "slug": "ragost-deft-gastronaut", "name": "Ragost, Deft Gastronaut",
    "colors": "RW", "edhrec_decks": 20422, "edhrec_rank": 85, "scryfall_id": "…",
    "recommended": 280, "owned": 99, "free": 97,
    "coverage_pct": 54.0, "coverage_free_pct": 52.9,
    "core": 75, "core_owned": 51, "core_in_decks": 0,
    "missing_core_cost_eur": 95.42, "missing_core_unpriced": 0,
    "have_commander": true, "commander_price_eur": 0.26, "total_cost_eur": 95.42,
    "built_deck": null,
    "bracket": 3, "bracket_counts": { "2": 9767, "3": 6246, "4": 3419, "5": 990 },
    "salt": 0.17, "game_changers": 9, "game_changers_core": 0,
    "themes": ["Artifacts", "Burn", "Lifegain", "Tokens", "Food", "Combo"]
  } ]
}
```

`data/commanders/<slug>.json` : les mêmes champs que ci-dessus, plus `generated` et `cards` :
```json
{ "name": "Sol Ring", "category": "Mana Artifacts",
  "usage_pct": 88.8, "decks_with_card": 18130, "decks_possible": 20422, "synergy_pct": 4.4,
  "scryfall_id": "…", "price_eur": 0.73, "price_usd": 1.5, "game_changer": false, "core": true,
  "owned": true, "qty_owned": 3, "qty_free": 2, "owned_as": "Sol Ring",
  "in_decks": [ { "deck": "Jodah", "qty": 1 } ] }
```

Images : `https://api.scryfall.com/cards/<scryfall_id>?format=image&version=normal`.

## Sources

- [EDHREC](https://edhrec.com) — listes de cartes, % d'utilisation, brackets, salt, thèmes
  (endpoint JSON `json.edhrec.com/pages/commanders/<slug>.json`).
- [Scryfall](https://scryfall.com/docs/api) — prix (Cardmarket €, TCGplayer $), Game Changers, images.

Les deux sont interrogés poliment (pause entre les requêtes, cache de 7 jours).
