#!/usr/bin/env python3
"""Moxi — trouver les decks Commander constructibles avec sa collection.

Pour chaque commandant populaire sur EDHREC (dans l'ordre de popularité) :
récupère les cartes conseillées et leur % d'utilisation, regarde si tu les
possèdes (et si elles sont déjà dans un de tes decks), ajoute prix et niveau
de puissance, puis enregistre le tout en JSON pour l'app web.

  data/index.json                 résumé de tous les commandants traités
  data/commanders/<slug>.json     détail carte par carte d'un commandant
  decks/*.csv | *.txt             tes decks montés (exports ManaBox) — facultatif

Exemples :
  python3 moxi.py collect --top 300            # traite les 300 premiers (reprend où il s'est arrêté)
  python3 moxi.py rescore                      # après un nouvel export ManaBox : recalcul sans téléchargement
  python3 moxi.py rank --colors RW --max-bracket 3 --not-owned
  python3 moxi.py deck ragost --export ragost.txt   # nom partiel accepté
  python3 moxi.py serve                        # app web sur http://127.0.0.1:8765

Caches : ./cache/edhrec (7 jours), ./cache/scryfall.json (prix, 7 jours).
Bibliothèque standard Python uniquement.
"""
import argparse, csv, gzip, json, os, re, sys, time, unicodedata, urllib.error, urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache", "edhrec")
SCRY_CACHE = os.path.join(HERE, "cache", "scryfall.json")
CHEAP_CACHE = os.path.join(HERE, "cache", "cheapest.json")  # prix de l'impression la moins chère, par nom
DATA = os.path.join(HERE, "data")
DECKS = os.path.join(HERE, "decks")
TAGS_FILE = os.path.join(HERE, "tags.json")
LOCK_FILE = os.path.join(HERE, "data", ".lock")
TAGS = {"favori": "★ favori", "a-tester": "à tester", "monte": "monté", "rejete": "rejeté"}
DEFAULT_WEIGHTS = {"coverage": 50, "cost": 25, "bracket": 15, "salt": 10}
COST_REF = 300   # € : au-delà, la note « coût » vaut 0
COVERAGE_REF = 60  # % : à partir de là, la note « couverture » est maximale
RELIABLE_DECKS = 1000  # decks EDHREC à partir desquels la liste conseillée est jugée fiable
RELIABILITY = 0.5      # force de la pénalité « peu de decks » (0 = aucune, 1 = maximale)
UA = {"User-Agent": "moxi-deckhelper/1.0", "Accept": "application/json"}
BASICS = {"plains", "island", "swamp", "mountain", "forest", "wastes",
          "snow-covered plains", "snow-covered island", "snow-covered swamp",
          "snow-covered mountain", "snow-covered forest"}
LAND_LISTS = {"Lands", "Utility Lands"}
# ordre des catégories sur les pages EDHREC (même liste que CAT_ORDER dans index.html)
CAT_ORDER = ["New Cards", "High Synergy Cards", "Top Cards", "Game Changers", "Creatures", "Instants", "Sorceries",
             "Utility Artifacts", "Enchantments", "Battles", "Planeswalkers", "Utility Lands", "Mana Artifacts", "Lands"]
SUMMARY_LISTS = {"New Cards", "Top Cards", "High Lift Cards", "High Synergy Cards", "Game Changers"}
COLOR_PAGES = ["w", "u", "b", "r", "g", "wu", "ub", "br", "rg", "gw", "wb", "ur", "bg", "rw", "gu",
               "wub", "ubr", "brg", "rgw", "gwu", "wbg", "urw", "bgu", "rwb", "gur",
               "wubr", "ubrg", "brgw", "rgwu", "gwub", "wubrg", "colorless"]
OFFLINE = float("inf")


# ---------- utilitaires ----------

def norm(name):
    """Nom normalisé : face avant, minuscules, sans accents."""
    name = name.split(" // ")[0].strip().lower()
    return "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))


def slugify(name):
    s = re.sub(r"[^a-z0-9\s-]", "", norm(name))
    return re.sub(r"[\s-]+", "-", s).strip("-")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_time(iso):
    """'2026-12-15T15:57:14Z' (UTC, stocké) → '15/12/2026 16:57' (heure locale, affichée)."""
    try:
        t = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return t.astimezone().strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return iso or "?"


def write_json(path, obj, indent=1):
    """Écriture atomique : un arrêt brutal ne laisse jamais un fichier à moitié écrit."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def http_json(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = dict(UA, **({"Content-Type": "application/json"} if body is not None else {}))
    err = None
    for attempt in range(3):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=30))
        except urllib.error.HTTPError as e:
            if 400 <= e.code < 500 and e.code != 429:
                raise  # page inexistante : inutile de réessayer
            err = e
        except Exception as e:
            err = e
        time.sleep(1 + attempt)
    raise err


def fetch_edhrec(path, max_age_days, refresh=False):
    """https://json.edhrec.com/pages/<path>.json, avec cache disque et suivi des redirections."""
    f = os.path.join(CACHE, path.replace("/", "__") + ".json")
    if not refresh and os.path.exists(f) and time.time() - os.path.getmtime(f) < max_age_days * 86400:
        data = read_json(f)
        if data.get("_redirect"):
            return fetch_edhrec(data["_redirect"], max_age_days, refresh)
        return None if data.get("_missing") else data
    if max_age_days == OFFLINE and not os.path.exists(f):
        return None
    try:
        data = http_json(f"https://json.edhrec.com/pages/{path}.json")
    except urllib.error.HTTPError as e:
        if 400 <= e.code < 500:  # pas de page : on s'en souvient pour ne pas redemander
            write_json(f, {"_missing": True, "status": e.code}, indent=None)
            time.sleep(0.15)
            return None
        print(f"  ! EDHREC {path}: {e}", file=sys.stderr)
        return read_json(f)
    except Exception as e:
        print(f"  ! EDHREC {path}: {e}", file=sys.stderr)
        return read_json(f)  # garde l'ancienne version si elle existe
    time.sleep(0.15)  # rester poli avec EDHREC
    if "redirect" in data:  # ex. commanders/rw → commanders/boros : on mémorise le lien
        write_json(f, {"_redirect": data["redirect"].lstrip("/")}, indent=None)
        return fetch_edhrec(data["redirect"].lstrip("/"), max_age_days, refresh)
    write_json(f, data, indent=None)
    return data


def cardlists(page):
    try:
        return page["container"]["json_dict"]["cardlists"]
    except (KeyError, TypeError):
        return []


# ---------- verrou, étiquettes, note ----------

class Lock:
    """Verrou exclusif sur data/.lock : un seul processus écrit les données à la fois.
    Libéré automatiquement si le processus meurt. Sans fcntl (Windows natif), pas de verrou."""

    def __enter__(self):
        try:
            import fcntl
        except ImportError:
            self.fh = None
            return self
        os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
        self.fh = open(LOCK_FILE, "a+")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.seek(0)
            sys.exit(f"Un autre moxi.py écrit déjà les données ({self.fh.read().strip() or 'pid inconnu'}). "
                     "Attends qu'il finisse ou arrête-le.")
        self.fh.seek(0)
        self.fh.truncate()
        self.fh.write(f"pid {os.getpid()}, {' '.join(sys.argv[1:])}")
        self.fh.flush()
        return self

    def __exit__(self, *exc):
        if self.fh:
            self.fh.close()  # ferme = libère le verrou


def load_tags():
    """tags.json : {slug: ["favori", "rejete", …]}. Partagé entre la CLI et l'app web."""
    return read_json(TAGS_FILE, {})


def save_tags(tags):
    write_json(TAGS_FILE, {k: sorted(set(v)) for k, v in sorted(tags.items()) if v})


def parse_weights(text):
    w = dict(DEFAULT_WEIGHTS)
    if text:
        parts = [float(x) for x in text.split(",")]
        if len(parts) != 4:
            sys.exit("--weights attend 4 nombres : couverture,coût,bracket,salt (ex. 50,25,15,10)")
        w = dict(zip(DEFAULT_WEIGHTS, parts))
    return w


def reliability(c):
    """Fiabilité de 0 à 1 selon le nombre de decks EDHREC (échelle log, 1 à partir de RELIABLE_DECKS)."""
    import math
    n = c.get("edhrec_decks") or 0
    return min(1.0, math.log10(n) / math.log10(RELIABLE_DECKS)) if n > 1 else 0.0


def build_score(c, w=DEFAULT_WEIGHTS, cost_ref=COST_REF, cov_ref=COVERAGE_REF, strength=RELIABILITY):
    """Note « constructible » sur 100. Même formule que buildScore() dans index.html.
    Les commandants peu joués ont des listes EDHREC peu fiables : note × (1 − force × (1 − fiabilité))."""
    cov = c.get("coverage_free_pct", c.get("coverage_pct")) or 0
    parts = {
        "coverage": min(cov / cov_ref, 1),
        "cost": max(0.0, 1 - (c.get("total_cost_eur") or 0) / cost_ref),
        "bracket": {1: 1, 2: 1, 3: 0.7, 4: 0.3, 5: 0}.get(c.get("bracket"), 0.5),
        "salt": max(0.0, 1 - c["salt"] / 3) if c.get("salt") is not None else 0.5,
    }
    tot = sum(w.values()) or 1
    raw = sum(parts[k] * w[k] for k in parts) / tot * 100
    return round(raw * (1 - strength * (1 - reliability(c))))


# ---------- barre de progression ----------

class Progress:
    """Barre sur stderr, redessinée sur place. Hors terminal (redirection), n'affiche que les lignes."""

    def __init__(self, total, label=""):
        self.total, self.label, self.n, self.t0 = max(total, 1), label, 0, time.time()
        self.tty = sys.stderr.isatty()
        self.current = ""

    def _bar(self):
        import shutil
        width = shutil.get_terminal_size((100, 20)).columns
        frac = self.n / self.total
        elapsed = time.time() - self.t0
        done_work = self.n - getattr(self, "skipped", 0)
        eta = elapsed / done_work * (self.total - self.n) if done_work > 0 else None
        eta_s = f"{int(eta // 60)}m{int(eta % 60):02d}s" if eta is not None else "--"
        left = f"{self.label} " if self.label else ""
        right = f" {self.n}/{self.total} {frac:4.0%}  reste {eta_s}  "
        size = max(10, min(40, width - len(left) - len(right) - 25))
        right += self.current
        fill = int(frac * size)
        return (left + "[" + "█" * fill + "░" * (size - fill) + "]" + right)[: width - 1]

    def _draw(self):
        if self.tty:
            sys.stderr.write("\r\033[K" + self._bar())
            sys.stderr.flush()

    def set(self, current):
        self.current = current
        self._draw()

    def advance(self, skipped=False):
        self.n += 1
        if skipped:
            self.skipped = getattr(self, "skipped", 0) + 1
        self._draw()

    def log(self, msg):
        """Écrit une ligne au-dessus de la barre."""
        if self.tty:
            sys.stderr.write("\r\033[K")
        print(msg, file=sys.stderr)
        self._draw()

    def close(self):
        if self.tty:
            sys.stderr.write("\r\033[K")
            sys.stderr.flush()


# ---------- Scryfall : prix et Game Changers ----------

class Scryfall:
    """Cache {scryfall_id: {eur, usd, game_changer, t}} alimenté par /cards/collection (75 ids par requête)."""

    def __init__(self, max_age_days, offline=False):
        self.db = read_json(SCRY_CACHE, {})
        self.max_age = max_age_days * 86400
        self.offline = offline
        self.dirty = False

    def ensure(self, ids, need_type=False):
        stale = [i for i in set(ids) if i and (i not in self.db or time.time() - self.db[i]["t"] > self.max_age
                                                              or (need_type and "land" not in self.db[i]))]
        if self.offline:
            stale = [i for i in stale if i not in self.db or (need_type and "land" not in self.db[i])]
        bar = Progress((len(stale) + 74) // 75, "Scryfall ") if len(stale) > 750 else None
        for k in range(0, len(stale), 75):
            chunk = stale[k:k + 75]
            if bar:
                bar.advance()
            try:
                res = http_json("https://api.scryfall.com/cards/collection",
                                {"identifiers": [{"id": i} for i in chunk]})
            except Exception as e:
                print(f"  ! Scryfall: {e}", file=sys.stderr)
                return
            for c in res.get("data", []):
                p = c.get("prices") or {}
                front = (c.get("card_faces") or [c])[0]
                tl = front.get("type_line") or c.get("type_line", "")
                text = front.get("oracle_text") or c.get("oracle_text", "")
                self.db[c["id"]] = {"eur": _f(p.get("eur")) or _f(p.get("eur_foil")),
                                    "usd": _f(p.get("usd")) or _f(p.get("usd_foil")),
                                    "game_changer": bool(c.get("game_changer")), "name": c.get("name"),
                                    "cmd": (c.get("legalities") or {}).get("commander") == "legal"
                                           and (("Legendary" in tl and "Creature" in tl) or "can be your commander" in text),
                                    "land": "Land" in tl, "basic": "Basic" in tl,
                                    "produced": c.get("produced_mana") or [], "ci": c.get("color_identity") or [],
                                    "t": time.time()}
            for nf in res.get("not_found", []):
                self.db[nf.get("id")] = {"eur": None, "usd": None, "game_changer": False, "cmd": False,
                                         "land": False, "basic": False, "produced": [], "ci": [], "t": time.time()}
            self.dirty = True
            if (k // 75) % 20 == 19:
                self.save()  # sauvegarde régulière : rien de perdu si on interrompt
            time.sleep(0.1)
        if bar:
            bar.close()

    def get(self, i):
        return self.db.get(i) or {}

    # --- impression la moins chère (fichier groupé Scryfall « default_cards ») ---
    # Le prix d'une carte suit l'impression choisie par EDHREC, parfois une édition de collection
    # (Volcanic Island Alpha : 11 900 €). On prend plutôt le prix le plus bas parmi les impressions papier.
    SKIP_SET_TYPES = {"memorabilia", "token", "funny", "minigame", "vanguard", "treasure_chest"}
    cheap = {}

    def load_cheapest(self, refresh):
        """refresh : retélécharger si le fichier a plus de max_age jours (jamais en mode hors ligne)."""
        c = read_json(CHEAP_CACHE, {})
        stale = not c or time.time() - c.get("t", 0) > self.max_age
        if refresh and stale and not self.offline:
            try:
                c = self._download_cheapest()
            except Exception as e:
                print(f"  ! prix les moins chers non mis à jour : {e}", file=sys.stderr)
        self.cheap = c.get("prices", {})

    def _download_cheapest(self):
        info = http_json("https://api.scryfall.com/bulk-data/default-cards")
        url = info.get("jsonl_download_uri") or info["download_uri"]
        size = info.get("compressed_size") or info.get("size") or 0
        print(f"Téléchargement des prix de toutes les impressions (Scryfall, {size / 1e6:.0f} Mo, une fois par semaine)…",
              file=sys.stderr)
        resp = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]}), timeout=120)
        raw = _CountingReader(resp)
        bar = Progress(100, "Prix     ") if size else None
        done_pct, best = 0, {}
        stream = gzip.GzipFile(fileobj=raw) if url.endswith(".gz") else raw
        for line in stream:
            line = line.strip().rstrip(b",")
            if not line.startswith(b"{"):
                continue  # format JSON classique : crochets du tableau
            c = json.loads(line)
            if (c.get("digital") or "paper" not in (c.get("games") or ["paper"]) or c.get("oversized")
                    or c.get("set_type") in self.SKIP_SET_TYPES
                    or c.get("layout") in ("token", "double_faced_token", "emblem", "art_series")):
                continue
            pr = c.get("prices") or {}
            eur = _f(pr.get("eur")) or _f(pr.get("eur_foil"))
            if eur is not None:  # on garde les 2 prix les plus bas de chaque carte
                best[norm(c["name"])] = sorted(best.get(norm(c["name"]), []) + [eur])[:2]
            pct = min(100, raw.n * 100 // size) if size else 0
            if bar and pct > done_pct:
                for _ in range(pct - done_pct):
                    bar.advance()
                done_pct = pct
        if bar:
            bar.close()
        # Prix aberrant : si le plus bas vaut moins du quart du suivant, c'est sans doute une erreur de
        # cote (Wheel of Fortune « Summer Magic » à 0,02 € alors que la carte vaut des centaines d'euros).
        prices = {k: (v[1] if len(v) == 2 and v[0] < v[1] / 4 else v[0]) for k, v in best.items()}
        out = {"t": time.time(), "source": url, "prices": prices}
        write_json(CHEAP_CACHE, out, indent=None)
        print(f"  {len(prices)} cartes avec un prix.", file=sys.stderr)
        return out

    def price(self, name, sid):
        """Prix en € de l'impression la moins chère ; à défaut, celui de l'impression EDHREC."""
        cheap = self.cheap.get(norm(name))
        own = self.get(sid).get("eur")
        if cheap is None:
            return own
        return cheap if own is None else min(cheap, own)

    def save(self):
        if self.dirty:
            write_json(SCRY_CACHE, self.db, indent=None)
            self.dirty = False


class _CountingReader:
    """Compte les octets lus (barre de progression du téléchargement)."""
    def __init__(self, f):
        self.f, self.n = f, 0

    def read(self, size=-1):
        b = self.f.read(size)
        self.n += len(b)
        return b


def _f(x):
    try:
        return float(x) if x not in (None, "") else None
    except ValueError:
        return None


# ---------- collection et decks ----------

def read_cards_file(path):
    """CSV ManaBox (colonnes Name/Quantity) ou texte '1 Nom (SET) 123'. Retourne Counter{nom normalisé: qté}."""
    out, display = Counter(), {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        head = fh.readline()
        fh.seek(0)
        if path.lower().endswith(".csv") and "name" in head.lower():
            for row in csv.DictReader(fh):
                row = {k.strip().lower(): v for k, v in row.items() if k}
                if not row.get("name"):
                    continue
                k = norm(row["name"])
                out[k] += int(row.get("quantity") or row.get("count") or 1)
                display.setdefault(k, row["name"])
        else:
            skip = False  # sections hors deck : maybeboard, sideboard…
            for line in fh:
                line = line.strip()
                header = line.lstrip("/#").strip().rstrip(":").lower()
                if line.startswith(("#", "//")) or header in ("commander", "deck", "sideboard", "maybeboard", "considering"):
                    if header:
                        skip = header in ("sideboard", "maybeboard", "considering")
                    continue
                if not line or skip:
                    continue
                m = re.match(r"^(\d+)\s*x?\s+(.+)$", line)
                qty, name = (int(m.group(1)), m.group(2)) if m else (1, line)
                name = re.sub(r"\s*\([A-Za-z0-9]+\).*$", "", name).strip()
                out[norm(name)] += qty
                display.setdefault(norm(name), name)
    return out, display


def deck_commander(path):
    """Commandant(s) d'un export texte ManaBox : les cartes de la section « // COMMANDER »."""
    out, section = [], None
    if not path.lower().endswith(".txt"):
        return out
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if line.startswith(("//", "#")):
                section = line.lstrip("/#").strip().rstrip(":").lower()
                continue
            if section == "commander" and not line and out:
                section = None  # ManaBox : une ligne vide sépare le commandant du reste du deck
                continue
            if section == "commander" and line:
                m = re.match(r"^(\d+)\s*x?\s+(.+)$", line)
                out.append(re.sub(r"\s*\([A-Za-z0-9]+\).*$", "", m.group(2) if m else line).strip())
    return out


def load_decks(paths):
    """{nom du deck: Counter}. Le nom = nom du fichier sans extension."""
    decks = {}
    for p in paths:
        cards, _ = read_cards_file(p)
        decks[os.path.splitext(os.path.basename(p))[0]] = cards
    return decks


def deck_files(args):
    files = list(args.deck or [])
    if os.path.isdir(args.decks_dir):
        files += sorted(os.path.join(args.decks_dir, f) for f in os.listdir(args.decks_dir)
                        if f.lower().endswith((".csv", ".txt")))
    return files


def collection_ids(path):
    """Scryfall ID de chaque carte de l'export ManaBox (colonne « Scryfall ID »)."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return sorted({row.get("Scryfall ID") for row in csv.DictReader(fh) if row.get("Scryfall ID")})


class Pool:
    """Collection + decks montés : combien j'en ai, combien sont libres, dans quels decks."""

    def __init__(self, args):
        self.owned, self.display = read_cards_file(args.collection)
        self.ids = collection_ids(args.collection)
        self._lands = None
        files = deck_files(args)
        self.decks = load_decks(files)
        self.commander_of = {}  # deck → [commandant(s)] lus dans la section « // COMMANDER »
        for f in files:
            cmds = deck_commander(f)
            if cmds:
                self.commander_of[os.path.splitext(os.path.basename(f))[0]] = cmds
        self.deck_commanders = [n for cmds in self.commander_of.values() for n in cmds]
        self.in_decks = defaultdict(list)
        for deck, cards in self.decks.items():
            for k, q in cards.items():
                self.in_decks[k].append({"deck": deck, "qty": q})

    def info(self, name):
        k = norm(name)
        q = self.owned.get(k, 0)
        used = sum(d["qty"] for d in self.in_decks.get(k, []))
        return q, max(q - used, 0), self.in_decks.get(k, [])

    def lands(self, scry):
        """Terrains non basiques de la collection : [{name, qty, free, ci, produced}] (calculé une fois)."""
        if self._lands is None:
            scry.ensure(self.ids, need_type=True)
            seen = {}
            for i in self.ids:
                s = scry.get(i)
                if s.get("land") and not s.get("basic") and s.get("name"):
                    q, free, _ = self.info(s["name"])
                    seen[norm(s["name"])] = {"name": s["name"], "qty": q, "free": free,
                                             "ci": set(s.get("ci") or []), "produced": set(s.get("produced") or [])}
            self._lands = list(seen.values())
        return self._lands

    def mana_base(self, colors, scry):
        """Mes terrains non basiques jouables avec ces couleurs : total, libres, libres qui fixent ≥ 2 couleurs."""
        want = set(colors) - {"C"}
        fit = [l for l in self.lands(scry)
               if l["ci"] <= want and (not want or l["produced"] & want or not l["produced"])]
        fixing = lambda l: len(l["produced"] & want) >= 2
        return {"lands_owned": len(fit), "lands_free": sum(l["free"] > 0 for l in fit),
                "lands_fixing_free": sum(l["free"] > 0 and fixing(l) for l in fit) if len(want) >= 2 else None}

    def deck_with_commander(self, name):
        """Deck dont ce commandant est LE commandant. Sans section « // COMMANDER » (ex. CSV),
        repli : le deck qui contient la carte."""
        k = norm(name)
        for d, cards in self.decks.items():
            cmds = self.commander_of.get(d)
            if (cmds and k in {norm(c) for c in cmds}) or (not cmds and k in cards):
                return d
        return None

    def meta(self, args):
        return {"file": os.path.basename(args.collection), "cards": sum(self.owned.values()),
                "decks": {d: sum(c.values()) for d, c in self.decks.items()}}


# ---------- EDHREC ----------

def popular_commanders(args, color_pages=False):
    """Classement global de popularité (nombre de decks EDHREC), sans doublon.
    Les pages par couleur (100 commandants chacune) sont téléchargées si color_pages ;
    sinon on n'utilise que celles déjà en cache, pour garder des rangs stables au-delà du top 100."""
    found = {}
    pages = [("commanders/year", args.max_age)] + [
        (f"commanders/{ci}", args.max_age if color_pages else OFFLINE) for ci in COLOR_PAGES]
    bar = Progress(len(pages), "Listes ")
    for p, age in pages:
        bar.set(p.split("/")[-1])
        page = fetch_edhrec(p, age, args.refresh and age != OFFLINE)
        bar.advance()
        for cl in cardlists(page):
            for c in cl["cardviews"]:
                if c["sanitized"] not in found or c.get("num_decks", 0) > found[c["sanitized"]]["num_decks"]:
                    found[c["sanitized"]] = {"slug": c["sanitized"], "name": c["name"], "num_decks": c.get("num_decks", 0)}
    bar.close()
    return sorted(found.values(), key=lambda c: -c["num_decks"])


def color_commanders(colors, args):
    """Les 100 commandants EDHREC d'une identité de couleurs exacte (ex. RW, C)."""
    code = "colorless" if colors.upper() == "C" else colors.lower()
    out = []
    for cl in cardlists(fetch_edhrec(f"commanders/{code}", args.max_age, args.refresh)):
        out += [{"slug": c["sanitized"], "name": c["name"]} for c in cl["cardviews"]]
    if not out:
        print(f"  ! couleurs « {colors} » inconnues d'EDHREC", file=sys.stderr)
    return out


def theme_commanders(theme, args):
    """Commandants d'un thème EDHREC (ex. food, equipment, tokens), éventuellement « food/boros »."""
    out = []
    for cl in cardlists(fetch_edhrec(f"tags/{slugify(theme.split('/')[0])}" + (
            "/" + theme.split("/")[1] if "/" in theme else ""), args.max_age, args.refresh)):
        if "Commanders" in (cl.get("header") or ""):
            out += [{"slug": c["sanitized"], "name": c["name"]} for c in cl["cardviews"]]
    if not out:
        print(f"  ! thème « {theme} » introuvable sur EDHREC (exemples : food, equipment, tokens, lifegain)",
              file=sys.stderr)
    return out


def owned_commanders(args, scry):
    """Toutes les cartes de la collection qui peuvent être commandant (via Scryfall)."""
    ids = collection_ids(args.collection)
    print(f"Recherche des commandants possibles parmi {len(ids)} cartes de la collection…", file=sys.stderr)
    scry.ensure(ids, need_type=True)
    scry.save()
    names = sorted({scry.get(i)["name"] for i in ids if scry.get(i).get("cmd") and scry.get(i).get("name")})
    return [{"slug": slugify(n), "name": n} for n in names]


def typical_bracket(counts):
    """Bracket médian des decks EDHREC (1 = exhibition … 5 = cEDH)."""
    if not counts:
        return None
    flat = sorted((int(b), n) for b, n in counts.items() if str(b).isdigit())
    total = sum(n for _, n in flat)
    acc = 0
    for b, n in flat:
        acc += n
        if acc >= total / 2:
            return b
    return None


def analyse(slug, pool, scry, args, max_age=None):
    """Cartes conseillées d'un commandant + possession + prix. None si introuvable."""
    page = fetch_edhrec(f"commanders/{slug}", args.max_age if max_age is None else max_age, args.refresh)
    jd = (page or {}).get("container", {}).get("json_dict", {})
    if not jd.get("cardlists"):
        return None
    card = jd.get("card", {})
    cards = {}
    for cl in jd["cardlists"]:
        header = cl.get("header", "")
        for c in cl["cardviews"]:
            n = c["name"]
            if norm(n) in BASICS:
                continue
            with_card, possible = c.get("num_decks", 0), c.get("potential_decks") or 0
            e = cards.setdefault(n, {"name": n, "category": None, "usage_pct": 0, "decks_with_card": 0,
                                     "decks_possible": 0, "synergy_pct": None, "scryfall_id": c.get("id")})
            if header not in SUMMARY_LISTS and e["category"] is None:
                e["category"] = header
            if possible and with_card / possible * 100 >= e["usage_pct"]:
                e.update(usage_pct=round(with_card / possible * 100, 1), decks_with_card=with_card, decks_possible=possible)
            if c.get("synergy") is not None:
                e["synergy_pct"] = round(c["synergy"] * 100, 1)

    scry.ensure([e["scryfall_id"] for e in cards.values()], need_type=True)
    for e in cards.values():
        e["category"] = e["category"] or "Top Cards"
        q, free, where = pool.info(e["name"])
        s = scry.get(e["scryfall_id"])
        e.update(owned=q > 0, qty_owned=q, qty_free=free, in_decks=where,
                 price_eur=scry.price(e["name"], e["scryfall_id"]), price_usd=s.get("usd"), game_changer=s.get("game_changer", False),
                 land=s["land"] if "land" in s else e["category"] in LAND_LISTS)
        if q:
            e["owned_as"] = pool.display.get(norm(e["name"]))
    lst = sorted(cards.values(), key=lambda e: -e["usage_pct"])

    name = card.get("name") or slug
    core_min = args.core * 100  # seuil des « terrains du cœur » (information, hors note)
    # Les terrains sont interchangeables : couverture, cœur et coût portent sur les SORTS ;
    # les terrains sont résumés à part (base de mana).
    spells = [e for e in lst if not e["land"]]
    lands = [e for e in lst if e["land"]]
    total = sum(e["usage_pct"] for e in spells) or 1
    total_all = sum(e["usage_pct"] for e in lst) or 1
    # Cœur = les N sorts les plus joués (et pas « joués dans ≥ 30 % des decks » : pour les commandants
    # aux listes éparpillées, comme Garth One-Eye, ce seuil ne retenait que 8 sorts et le coût tombait à 3 €).
    core = spells[:args.core_size]
    for e in lst:
        e["core"] = False
    for e in core:
        e["core"] = True
    missing_core = [e for e in core if not e["owned"]]
    core_lands_missing = [e for e in lands if e["usage_pct"] >= core_min and not e["owned"]]
    cmd_q, cmd_free, _ = pool.info(name)
    cmd_price = ((card.get("prices") or {}).get("cardmarket") or {}).get("price")
    cheap_cmd = scry.cheap.get(norm(name))
    if cheap_cmd is not None and (cmd_price is None or cheap_cmd < cmd_price):
        cmd_price = cheap_cmd
    gcs = [e for e in lst if e["game_changer"]]
    pct = lambda cs: round(sum(e["usage_pct"] for e in cs) / total * 100, 1)
    summary = {
        "slug": slug, "name": name,
        "colors": "".join(card.get("color_identity") or []) or "C",
        "edhrec_decks": card.get("num_decks") or 0,
        "edhrec_rank": card.get("rank"),  # rang officiel EDHREC (popularité)
        "recommended": len(spells),
        "owned": sum(e["owned"] for e in spells),
        "free": sum(e["qty_free"] > 0 for e in spells),
        "coverage_pct": pct([e for e in spells if e["owned"]]),
        "coverage_free_pct": pct([e for e in spells if e["qty_free"] > 0]),
        "coverage_all_pct": round(sum(e["usage_pct"] for e in lst if e["owned"]) / total_all * 100, 1),
        "lands_recommended": len(lands),
        "lands_recommended_owned": sum(e["owned"] for e in lands),
        "missing_core_lands_cost_eur": round(sum(e["price_eur"] or 0 for e in core_lands_missing), 2),
        "core": len(core),
        "core_owned": len(core) - len(missing_core),
        "core_in_decks": sum(e["owned"] and not e["qty_free"] for e in core),
        "missing_core_cost_eur": round(sum(e["price_eur"] or 0 for e in missing_core), 2),
        "missing_core_unpriced": sum(e["price_eur"] is None for e in missing_core),
        "have_commander": cmd_q > 0,
        "commander_price_eur": cmd_price,
        "built_deck": pool.deck_with_commander(name),
        "bracket_counts": page.get("bracket_counts") or {},
        "bracket": typical_bracket(page.get("bracket_counts")),
        "salt": round(card["salt"], 2) if card.get("salt") is not None else None,
        "game_changers": len(gcs),
        "game_changers_core": sum(e["core"] for e in gcs),
        "themes": [t["value"] for t in (page.get("tag_counts") or [])[:6]],
        "scryfall_id": card.get("id"),
    }
    summary.update(pool.mana_base(summary["colors"], scry))
    summary["total_cost_eur"] = round(summary["missing_core_cost_eur"]
                                      + (0 if cmd_q or not cmd_price else cmd_price), 2)
    return summary, lst


def save_commander(summary, cards, rank, generated=None):
    """generated = date des données EDHREC (conservée par rescore, qui ne retélécharge rien)."""
    summary["rank"] = rank
    summary["generated"] = generated or now()
    write_json(os.path.join(DATA, "commanders", f"{summary['slug']}.json"), {**summary, "cards": cards})


def save_index(done, pool, args):
    write_json(os.path.join(DATA, "index.json"), {
        "generated": now(), "collection": pool.meta(args), "core_threshold_pct": round(args.core * 100),
        "core_size": args.core_size,
        "source": "EDHREC + Scryfall (prix Cardmarket en €)",
        "commanders": sorted(done.values(), key=lambda s: s.get("rank") or 10**6)})


def load_index():
    return read_json(os.path.join(DATA, "index.json"), {})


def age_days(summary):
    """Âge des données d'un commandant, en jours (inf si inconnu)."""
    g = summary.get("generated")
    if not g:
        g = read_json(os.path.join(DATA, "commanders", f"{summary['slug']}.json"), {}).get("generated")
    if not g:
        return float("inf")
    return (datetime.now(timezone.utc) - datetime.strptime(g, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).days


# ---------- commandes ----------

def cmd_collect(args):
    with Lock():
        _collect(args)


def _collect(args):
    pool, scry = Pool(args), Scryfall(args.max_age)
    scry.load_cheapest(refresh=True)
    previous = {c["slug"]: c for c in load_index().get("commanders", [])}

    # 1. classement global → rangs (les pages déjà en cache servent aussi au-delà du top demandé)
    ranking = popular_commanders(args, color_pages=args.top > 100 or bool(getattr(args, "next", 0)))
    rank_of = {c["slug"]: i for i, c in enumerate(ranking, 1)}

    # 2. candidats : top N + sources supplémentaires + tout ce qui est déjà enregistré (pour le rafraîchir)
    cands, seen = [], set()

    def add(items, why):
        n = 0
        for c in items:
            if c["slug"] not in seen:
                seen.add(c["slug"])
                cands.append({**c, "why": why})
                n += 1
        return n

    add(ranking[: args.top], "top")
    if getattr(args, "next", 0):
        nxt = [c for c in ranking if c["slug"] not in previous][: args.next]
        if nxt:
            first, last = rank_of[nxt[0]["slug"]], rank_of[nxt[-1]["slug"]]
            print(f"Suite du classement : {len(nxt)} commandants non scannés, du n°{first} au n°{last}.", file=sys.stderr)
        else:
            print(f"Tous les {len(ranking)} commandants du classement connu sont déjà scannés.", file=sys.stderr)
        add(nxt, "suite")
    for col in args.colors or []:
        print(f"Couleurs {col.upper()} : {add(color_commanders(col, args), 'couleurs')} commandant(s) en plus", file=sys.stderr)
    for th in args.theme or []:
        print(f"Thème {th} : {add(theme_commanders(th, args), 'thème')} commandant(s) en plus", file=sys.stderr)
    if args.owned:
        print(f"Collection : {add(owned_commanders(args, scry), 'collection')} commandant(s) en plus", file=sys.stderr)
    n = add([{"slug": slugify(c), "name": c} for c in pool.deck_commanders], "mes decks")  # toujours suivis
    if n:
        print(f"Mes decks : {n} commandant(s) en plus", file=sys.stderr)
    add(previous.values(), "déjà enregistré")

    def todo(c):
        old = previous.get(c["slug"])
        return args.force or old is None or age_days(old) >= args.max_age

    work = [c for c in cands if todo(c)]
    stale = sum(1 for c in work if c["slug"] in previous)
    print(f"{len(cands)} commandants : {len(cands) - len(work)} à jour, {len(work) - stale} nouveaux, "
          f"{stale} à rafraîchir (> {args.max_age:g} jours). {len(pool.decks)} deck(s) monté(s).", file=sys.stderr)

    # 3. rangs à jour pour tout le monde, y compris ceux qu'on ne retraite pas
    done = {}
    for slug, c in previous.items():
        c["rank"] = rank_of.get(slug)
        done[slug] = c

    bar = Progress(len(work), "Commandants ")
    new, missing = 0, []
    try:
        for c in work:
            bar.set(c["name"])
            res = analyse(c["slug"], pool, scry, args)
            bar.advance()
            if not res:
                missing.append(c["name"])
                if args.verbose:
                    bar.log(f"  ! {c['name']} : pas de page EDHREC, ignoré")
                continue
            summary, cards = res
            save_commander(summary, cards, rank_of.get(c["slug"]))
            done[c["slug"]] = summary
            save_index(done, pool, args)
            scry.save()
            new += 1
            if args.verbose:
                r = summary["rank"]
                bar.log(f"  #{r or '–':<5} {summary['coverage_pct']:>5}%  {summary['owned']:>3}/{summary['recommended']:<3} "
                        f"B{summary['bracket'] or '?'}  {summary['total_cost_eur']:>7.2f}€  {summary['name']}  ({c['why']})")
    except KeyboardInterrupt:
        bar.close()
        print(f"\nInterrompu. Relance la même commande pour reprendre.", file=sys.stderr)
    finally:
        bar.close()
        scry.save()
        if done:
            save_index(done, pool, args)
    if missing:
        print(f"{len(missing)} sans page EDHREC (peu joués ou noms différents) : "
              + ", ".join(missing[:8]) + (" …" if len(missing) > 8 else ""), file=sys.stderr)
    print(f"{new} commandant(s) enregistré(s) en {time.time() - bar.t0:.0f}s → {os.path.join(DATA, 'index.json')}",
          file=sys.stderr)


def cmd_next(args):
    """Scanne les N commandants suivants du classement EDHREC qui ne sont pas encore enregistrés."""
    args.top, args.colors, args.theme, args.owned, args.force = 0, None, None, False, False
    cmd_collect(args)


def cmd_rescore(args):
    with Lock():
        _rescore(args)


def _rescore(args):
    """Recalcule possession, decks et coût depuis les caches, sans retélécharger EDHREC."""
    pool = Pool(args)
    scry = Scryfall(args.max_age if args.prices else OFFLINE, offline=not args.prices)
    scry.load_cheapest(refresh=args.prices)
    old = load_index().get("commanders", [])
    if not old:
        sys.exit("Rien à recalculer : lance d'abord  python3 moxi.py collect")
    known = {c["slug"] for c in old}
    old += [{"slug": slugify(c), "name": c} for c in pool.deck_commanders if slugify(c) not in known]  # mes decks
    done, t0 = {}, time.time()
    # une seule passe Scryfall pour toutes les cartes (plutôt que commandant par commandant)
    ids = set(pool.ids)
    for c in old:
        d = read_json(os.path.join(DATA, "commanders", f"{c['slug']}.json"), {})
        ids.update(e.get("scryfall_id") for e in d.get("cards", []))
    scry.ensure([i for i in ids if i], need_type=True)
    scry.save()
    bar = Progress(len(old), "Recalcul ")
    for c in old:
        bar.advance()
        res = analyse(c["slug"], pool, scry, args, max_age=OFFLINE)
        if not res:
            bar.log(f"  ! {c['name']} : page EDHREC absente du cache, conservé tel quel")
            done[c["slug"]] = c
            continue
        summary, cards = res
        old_gen = c.get("generated") or read_json(os.path.join(DATA, "commanders", f"{c['slug']}.json"), {}).get("generated")
        save_commander(summary, cards, c.get("rank"), generated=old_gen)
        done[c["slug"]] = summary
    bar.close()
    scry.save()
    save_index(done, pool, args)
    print(f"{len(done)} commandants recalculés en {time.time() - t0:.1f}s "
          f"(collection {sum(pool.owned.values())} cartes, {len(pool.decks)} deck(s) monté(s)).", file=sys.stderr)


def color_match(ci, wanted):
    if not wanted:
        return True
    return ci == "C" if wanted.upper() == "C" else set(ci) == set(wanted.upper())


def cmd_rank(args):
    index = load_index()
    if not index:
        sys.exit("Pas de données : lance d'abord  python3 moxi.py collect")
    tags = load_tags()
    w = parse_weights(args.weights)
    skip = {norm(s) for s in args.skip or []}

    def keep(c):
        t = tags.get(c["slug"], [])
        return (color_match(c["colors"], args.colors) and norm(c["name"]) not in skip
                and not (args.not_owned and c.get("have_commander"))
                and not (args.not_built and (c.get("built_deck") or "monte" in t))
                and (args.show_rejected or "rejete" not in t)
                and (not args.tag or args.tag in t)
                and (args.max_bracket is None or (c.get("bracket") or 9) <= args.max_bracket)
                and (args.min_bracket is None or (c.get("bracket") or 0) >= args.min_bracket)
                and (args.max_cost is None or c.get("total_cost_eur", 0) <= args.max_cost))

    rows = [dict(c, score=build_score(c, w, args.cost_ref, strength=args.reliability))
            for c in index["commanders"] if keep(c) and (c.get("edhrec_decks") or 0) >= args.min_decks]
    asc = args.sort in ("total_cost_eur", "rank", "edhrec_rank", "salt")  # plus petit = mieux
    rows.sort(key=lambda r: (r.get(args.sort) is None, (r.get(args.sort) or 0) * (1 if asc else -1)))
    col = index.get("collection", {})
    hidden = sum(1 for c in index["commanders"] if "rejete" in tags.get(c["slug"], []))
    print(f"Données du {local_time(index['generated'])} — {col.get('file')} ({col.get('cards')} cartes)"
          + (f", decks : {', '.join(col.get('decks', {}))}" if col.get("decks") else "")
          + (f" · {hidden} rejeté(s) masqué(s)" if hidden and not args.show_rejected else ""))
    print(f"\n{'Note':>4}  {'EDHREC':>6}  {'Couv.':>6} {'Libre':>6}  {'Possédées':>9}  {'Cœur':>7}  {'Coût':>8}  {'Terr.':>5}  B  Salt  {'Coul.':<6} Commandant")
    for r in rows[: args.top]:
        marks = (" ★ possédé" if r.get("have_commander") else "") \
            + (f" ▣ {r['built_deck']}" if r.get("built_deck") else "") \
            + "".join(f" [{TAGS.get(t, t)}]" for t in tags.get(r["slug"], []))
        salt = f"{r['salt']:.1f}" if r.get("salt") is not None else "  ?"
        print(f"{r['score']:>4}  {'#' + str(r['edhrec_rank']) if r.get('edhrec_rank') else '–':>6}  {r['coverage_pct']:>5}% {r.get('coverage_free_pct', r['coverage_pct']):>5}%  "
              f"{r['owned']:>4}/{r['recommended']:<4}  {r['core_owned']:>3}/{r['core']:<3}  "
              f"{r.get('total_cost_eur', 0):>7.2f}€  {r.get('lands_free', '?'):>5}  {r.get('bracket') or '?'}  {salt:>4}  {r['colors']:<6} {r['name']}{marks}")
    print(f"\nNote   = note « constructible » /100 : couverture {w['coverage']:g}, coût {w['cost']:g}, "
          f"bracket {w['bracket']:g}, salt {w['salt']:g} (--weights), réduite si < {RELIABLE_DECKS} decks "
          f"EDHREC (force {args.reliability:g}, --reliability)."
          f"\nCouv.  = part des cartes conseillées possédées, pondérée par leur % d'utilisation ; Libre = hors decks montés."
          f"\nCouverture, possédées, cœur et coût portent sur les sorts ; les terrains sont interchangeables."
          f"\nTerr.  = mes terrains non basiques libres jouables dans ces couleurs (base de mana)."
          f"\nEDHREC = rang de popularité officiel sur EDHREC."
          f"\nCœur   = les {index.get('core_size', 30)} sorts les plus joués avec ce commandant.  "
          f"Coût = cœur manquant + commandant (Cardmarket).  B = bracket typique.")


def cmd_tag(args):
    tags = load_tags()
    if not args.commander:
        if not tags:
            print("Aucune étiquette. Ex. : python3 moxi.py tag toxrill rejete")
        names = {c["slug"]: c["name"] for c in load_index().get("commanders", [])}
        for slug, t in sorted(tags.items()):
            print(f"  {names.get(slug, slug):<40} {', '.join(TAGS.get(x, x) for x in t)}")
        return
    slug = find_slug(args.commander)
    cur = set(tags.get(slug, []))
    for t in args.tags:
        if t not in TAGS:
            sys.exit(f"Étiquette inconnue « {t} ». Possibles : {', '.join(TAGS)}")
        (cur.discard if args.remove else cur.add)(t)
    if args.clear:
        cur = set()
    tags[slug] = sorted(cur)
    save_tags(tags)
    print(f"{slug} : {', '.join(TAGS[t] for t in sorted(cur)) or 'aucune étiquette'}")


def find_slug(query):
    """Slug exact, sinon recherche partielle dans data/index.json (ex. « ragost »)."""
    slug = slugify(query)
    if os.path.exists(os.path.join(DATA, "commanders", f"{slug}.json")):
        return slug
    hits = [c for c in load_index().get("commanders", []) if norm(query) in norm(c["name"])]
    if len(hits) == 1:
        return hits[0]["slug"]
    if len(hits) > 1:
        sys.exit("Plusieurs commandants correspondent :\n" + "\n".join(f"  {c['name']}" for c in hits))
    return slug  # inconnu localement : on tentera EDHREC


def cmd_deck(args):
    slug = find_slug(args.commander)
    path = os.path.join(DATA, "commanders", f"{slug}.json")
    d = read_json(path)
    in_index = any(c["slug"] == slug for c in load_index().get("commanders", []))
    if not d or args.update or "bracket_counts" not in d or not in_index:  # absent, ancien format ou hors index
        with Lock():
            pool, scry = Pool(args), Scryfall(args.max_age)
            scry.load_cheapest(refresh=True)
            res = analyse(slug, pool, scry, args)
            scry.save()
            if not res:
                sys.exit(f"Commandant introuvable sur EDHREC : {args.commander} (slug : {slug})")
            summary, cards = res
            rank_of = {c["slug"]: i for i, c in enumerate(popular_commanders(args), 1)}
            save_commander(summary, cards, rank_of.get(slug))
            index = load_index()
            done = {c["slug"]: c for c in index.get("commanders", [])}
            done[slug] = summary
            save_index(done, pool, args)
            d = read_json(path)

    print(f"# {d['name']} [{d['colors']}] — #{d.get('edhrec_rank') or '?'} sur EDHREC, {d['edhrec_decks']} decks · bracket typique {d.get('bracket') or '?'}"
          f" · salt {d.get('salt')}")
    print(f"Couverture {d['coverage_pct']}% (libre {d.get('coverage_free_pct')}%) · {d['owned']}/{d['recommended']} possédées · "
          f"cœur {d['core_owned']}/{d['core']} · commandant {'possédé' if d['have_commander'] else 'À ACHETER'}"
          + (f" · déjà monté : {d['built_deck']}" if d.get("built_deck") else ""))
    fx = f", dont {d['lands_fixing_free']} qui fixent ≥ 2 couleurs" if d.get("lands_fixing_free") is not None else ""
    print(f"Base de mana : {d.get('lands_free', '?')} terrains non basiques libres dans ces couleurs{fx} · "
          f"terrains conseillés possédés {d.get('lands_recommended_owned', '?')}/{d.get('lands_recommended', '?')}"
          + (f" · terrains du cœur manquants {d['missing_core_lands_cost_eur']:.2f}€ (hors note)" if d.get("missing_core_lands_cost_eur") else ""))
    print(f"Coût pour compléter le cœur (sorts) : {d.get('missing_core_cost_eur', 0):.2f}€"
          + (f" (+ {d['missing_core_unpriced']} sans prix)" if d.get("missing_core_unpriced") else "")
          + ("" if d["have_commander"] else f" · commandant {d.get('commander_price_eur') or '?'}€")
          + f" · Game Changers conseillés : {d.get('game_changers', 0)}")
    if d.get("themes"):
        print("Thèmes : " + ", ".join(d["themes"]))
    t = load_tags().get(d["slug"], [])
    print(f"Note constructible : {build_score(d)}/100 (fiabilité {reliability(d):.0%})" + (f" · étiquettes : {', '.join(TAGS.get(x, x) for x in t)}" if t else ""))

    def where(e):
        return "  [dans " + ", ".join(f"{w['deck']}" for w in e["in_decks"]) + "]" if e.get("in_decks") else ""

    cats = {}
    for e in d["cards"]:
        cats.setdefault(e["category"], []).append(e)
    rank = lambda c: CAT_ORDER.index(c) if c in CAT_ORDER else len(CAT_ORDER)
    cats = dict(sorted(cats.items(), key=lambda kv: rank(kv[0])))
    print("\n## Possédées (% d'utilisation avec ce commandant)")
    for cat, cards in cats.items():
        mine = [e for e in cards if e["owned"]]
        if mine:
            print(f"\n### {cat} ({len(mine)})")
            for e in mine:
                gc = " ◆GC" if e.get("game_changer") else ""
                qty = f"  ×{e['qty_owned']}" if e["qty_owned"] > 1 else ""
                print(f"  {e['usage_pct']:>5}%  {e['owned_as']}{qty}{gc}{where(e)}")
    missing = [e for e in d["cards"] if not e["owned"] and e["usage_pct"] >= args.missing_threshold]
    print(f"\n## Manquantes jouées dans ≥{args.missing_threshold}% des decks ({len(missing)}, "
          f"{sum(e.get('price_eur') or 0 for e in missing):.2f}€)")
    for e in missing:
        p = f"{e['price_eur']:.2f}€" if e.get("price_eur") is not None else "  ?  "
        print(f"  {e['usage_pct']:>5}%  {p:>8}  {e['name']}  [{e['category']}]" + (" ◆GC" if e.get("game_changer") else ""))

    if args.export:
        with open(args.export, "w", encoding="utf-8") as fh:
            fh.write(f"1 {d['name']}\n")
            for e in d["cards"]:
                if e["owned"] and norm(e["name"]) != norm(d["name"]):
                    fh.write(f"1 {e['owned_as']}\n")
        print(f"\n→ cartes possédées exportées dans {args.export} (à réduire à 99 + terrains de base)")


def cmd_serve(args):
    import http.server, functools, webbrowser

    class Handler(http.server.SimpleHTTPRequestHandler):
        """Fichiers statiques + POST /api/tags pour enregistrer les étiquettes depuis l'app."""

        def do_POST(self):
            if self.path != "/api/tags":
                return self.send_error(404)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                slug, new = body["slug"], [t for t in body.get("tags", []) if t in TAGS]
                if not re.fullmatch(r"[a-z0-9-]+", slug):
                    raise ValueError("slug invalide")
            except Exception as e:
                return self.send_error(400, str(e))
            tags = load_tags()
            tags[slug] = new
            save_tags(tags)
            out = json.dumps(load_tags()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass  # terminal silencieux

    handler = functools.partial(Handler, directory=HERE)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Moxi sur {url}  (Ctrl+C pour arrêter)")
    if not args.no_open:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collection", default=os.path.join(HERE, "whiteBox.csv"), help="export CSV ManaBox")
    ap.add_argument("--decks-dir", default=DECKS, help="dossier des decks montés (défaut ./decks)")
    ap.add_argument("--deck", action="append", metavar="FICHIER", help="deck monté supplémentaire (répétable)")
    ap.add_argument("--max-age", type=float, default=7, help="durée des caches en jours (défaut 7)")
    ap.add_argument("--refresh", action="store_true", help="ignorer le cache EDHREC")
    ap.add_argument("--core-size", type=int, default=30, help="taille du « cœur » : les N sorts les plus joués (défaut 30)")
    ap.add_argument("--core", type=float, default=0.30, help="seuil d'utilisation des « terrains du cœur » (défaut 0.30)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="télécharger, comparer et enregistrer les données")
    c.add_argument("--top", type=int, default=100, help="nombre de commandants (défaut 100)")
    c.add_argument("--force", action="store_true", help="tout recalculer au lieu de reprendre")
    c.add_argument("-v", "--verbose", action="store_true", help="afficher le résultat de chaque commandant")
    c.add_argument("--colors", action="append", metavar="RW",
                   help="ajouter les 100 commandants EDHREC de ces couleurs exactes (répétable)")
    c.add_argument("--theme", action="append", metavar="THEME",
                   help="ajouter les commandants d'un thème EDHREC : food, equipment, tokens… ou food/boros (répétable)")
    c.add_argument("--owned", action="store_true", help="ajouter tous les commandants possibles de ma collection")
    c.set_defaults(func=cmd_collect)

    nx = sub.add_parser("next", help="scanner les N commandants suivants du classement (défaut 100)")
    nx.add_argument("next", nargs="?", type=int, default=100, metavar="N")
    nx.add_argument("-v", "--verbose", action="store_true", help="afficher le résultat de chaque commandant")
    nx.set_defaults(func=cmd_next)

    rs = sub.add_parser("rescore", help="recalculer après un nouvel export de collection ou de decks (hors ligne)")
    rs.add_argument("--prices", action="store_true", help="rafraîchir aussi les prix Scryfall périmés")
    rs.set_defaults(func=cmd_rescore)

    r = sub.add_parser("rank", help="afficher le classement depuis data/index.json")
    r.add_argument("--colors", help="identité exacte : RW, WUB, C…")
    r.add_argument("--top", type=int, default=40)
    r.add_argument("--sort", default="score",
                   choices=["score", "coverage_pct", "coverage_free_pct", "owned", "core_owned", "edhrec_decks",
                            "edhrec_rank", "total_cost_eur", "rank", "salt"])
    r.add_argument("--weights", metavar="C,P,B,S",
                   help="poids de la note : couverture,coût,bracket,salt (défaut 50,25,15,10)")
    r.add_argument("--cost-ref", type=float, default=COST_REF, help=f"coût (€) qui vaut 0 dans la note (défaut {COST_REF})")
    r.add_argument("--min-decks", type=int, default=0, help="ignorer les commandants avec moins de N decks EDHREC")
    r.add_argument("--reliability", type=float, default=RELIABILITY,
                   help=f"pénalité des commandants peu joués, 0 à 1 (défaut {RELIABILITY})")
    r.add_argument("--tag", choices=list(TAGS), help="seulement les commandants avec cette étiquette")
    r.add_argument("--show-rejected", action="store_true", help="afficher aussi les commandants « rejete »")
    r.add_argument("--skip", action="append", metavar="NOM", help="commandant à ignorer (répétable)")
    r.add_argument("--not-owned", action="store_true", help="seulement les commandants que je n'ai pas")
    r.add_argument("--not-built", action="store_true", help="masquer les commandants déjà montés en deck")
    r.add_argument("--max-bracket", type=int, help="bracket typique maximum (ex. 3)")
    r.add_argument("--min-bracket", type=int, help="bracket typique minimum (ex. 3)")
    r.add_argument("--max-cost", type=float, help="coût maximum pour compléter (€)")
    r.set_defaults(func=cmd_rank)

    d = sub.add_parser("deck", help="détail d'un commandant (calculé si absent)")
    d.add_argument("commander")
    d.add_argument("--missing-threshold", type=float, default=25, help="en %% (défaut 25)")
    d.add_argument("--update", action="store_true", help="recalculer même si déjà enregistré")
    d.add_argument("--export", help="écrire les cartes possédées dans un fichier texte")
    d.set_defaults(func=cmd_deck)

    t = sub.add_parser("tag", help="étiqueter un commandant : favori, a-tester, monte, rejete")
    t.add_argument("commander", nargs="?", help="nom (partiel accepté) ; sans argument : liste les étiquettes")
    t.add_argument("tags", nargs="*", metavar="ETIQUETTE")
    t.add_argument("--remove", action="store_true", help="retirer les étiquettes données")
    t.add_argument("--clear", action="store_true", help="retirer toutes les étiquettes")
    t.set_defaults(func=cmd_tag)

    s = sub.add_parser("serve", help="ouvrir l'app web sur http://127.0.0.1:8765")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-open", action="store_true", help="ne pas ouvrir le navigateur")
    s.set_defaults(func=cmd_serve)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
