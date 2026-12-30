#!/usr/bin/env python3
"""AniChart -> Sonarr: add this season's airing anime (and next season's
announced ones) from AniList to Sonarr, plus your own AniList lists.

A replacement for Sonarr's Trakt list, whose login token keeps getting revoked,
and for Sonarr's own AniList list, whose ID lookup ("anilist:<id>") often fails
with HTTP 500 for new shows.

AniList IDs are mapped to TVDB with the community anime-lists mapping
(github.com/Fribb/anime-lists). If a new show isn't mapped yet, the prequel's
mapping is tried, then a Sonarr title search, accepting only an exact title +
year match. Shows Sonarr already has and anything on Sonarr's import list
exclusions are skipped. Nothing is ever removed from Sonarr.

Settings come from a config file (--config FILE, KEY=VALUE lines) and/or
environment variables; environment variables win. See anichart-sonarr.conf.example.

  anichart-sonarr.py [--config FILE] [--dry-run]
"""
import argparse, json, os, re, shutil, subprocess, sys, time, unicodedata
import urllib.error, urllib.parse, urllib.request
from datetime import datetime

DEFAULTS = {
    "SONARR_URL": "http://localhost:8989",
    "SONARR_API_KEY": "",          # or SONARR_CONFIG: path to Sonarr's config.xml
    "SONARR_CONFIG": "",
    "DRY_RUN": "false",
    "SEASONAL": "true",            # the AniChart season list
    "LIST_MARKER": "[script]",     # Sonarr AniList lists with this in their name are imported
    "LIST_SKIP_FORMATS": "MOVIE,MUSIC",
    "PREVIEW_ALL_LISTS": "false",  # with DRY_RUN: also preview lists that aren't marked
    # what to fetch from AniList
    "FORMATS": "TV,TV_SHORT,ONA",
    "COUNTRY": "JP",
    "MIN_POPULARITY": "300",
    "LEFTOVER_MONTHS": "15",
    "INCLUDE_NEXT_SEASON": "true",
    "SKIP_GENRES": "",
    # how seasonal shows are added to Sonarr
    "ROOT_FOLDER": "",             # required for SEASONAL, e.g. /tv/Anime
    "QUALITY_PROFILE": "",         # required for SEASONAL, the profile's name
    "MONITOR": "future",
    "SEARCH_ON_ADD": "false",
    "SERIES_TYPE": "standard",
    "SEASON_FOLDER": "false",
    "TAGS": "anichart",
    "DATA_DIR": "",                # mapping cache + log; default ~/.cache/anichart-sonarr
    "NOTIFY": "auto",              # auto = Unraid notifications when running on Unraid; false = off
}

MAPPING_URL = "https://raw.githubusercontent.com/Fribb/anime-lists/master/anime-list-full.json"
UA = "anichart-sonarr/1.0 (+https://github.com/SailorMaya/anichart-sonarr)"
UNRAID_NOTIFY = "/usr/local/emhttp/webGui/scripts/notify"
C = {}
LOG = None


def load_config(path):
    c = dict(DEFAULTS)
    if path:
        for n, line in enumerate(open(path), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                sys.exit(f"{path}:{n}: expected KEY=VALUE")
            k, v = line.split("=", 1)
            v = v.split(" #")[0].strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            c[k.strip()] = v
    for k in DEFAULTS:
        if k in os.environ:
            c[k] = os.environ[k]
    return c


def yes(key):
    return str(C[key]).strip().lower() in ("1", "true", "yes", "on")


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M} {msg}"
    print(line, flush=True)
    if LOG:
        LOG.write(line + "\n")
        LOG.flush()


def notify(subject, desc, importance="normal"):
    mode = C["NOTIFY"].lower()
    if mode in ("auto", "unraid", "true") and os.access(UNRAID_NOTIFY, os.X_OK):
        subprocess.run([UNRAID_NOTIFY, "-e", "AniChart import", "-s", subject, "-d", desc,
                        "-i", importance], check=False)


# ---- HTTP -----------------------------------------------------------------
try:
    import ssl  # noqa: F401
    HAVE_SSL = True
except ImportError:      # e.g. Unraid's python3: fall back to curl for HTTPS
    HAVE_SSL = False


def request(url, data=None, headers=None, method=None, timeout=120):
    """Returns (status, body bytes). Doesn't raise on HTTP errors."""
    h = {"User-Agent": UA, **(headers or {})}
    payload = None
    if data is not None:
        payload = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    if url.startswith("https:") and not HAVE_SSL:
        if not shutil.which("curl"):
            raise RuntimeError("python has no ssl module and curl is not installed")
        args = ["curl", "-sS", "--max-time", str(timeout), "-w", "\n%{http_code}"]
        if method:
            args += ["-X", method]
        for k, v in h.items():
            args += ["-H", f"{k}: {v}"]
        if payload is not None:
            args += ["--data-binary", "@-"]
        p = subprocess.run(args + [url], input=payload, capture_output=True)
        if p.returncode != 0:
            raise RuntimeError(f"curl {url}: {p.stderr.decode().strip()}")
        body, _, code = p.stdout.rpartition(b"\n")
        return int(code), body
    req = urllib.request.Request(url, data=payload, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


# ---- Sonarr ---------------------------------------------------------------
class SonarrError(RuntimeError):
    pass


def sonarr_key():
    if C["SONARR_API_KEY"]:
        return C["SONARR_API_KEY"]
    if C["SONARR_CONFIG"]:
        m = re.search(r"<ApiKey>(.+?)</ApiKey>", open(C["SONARR_CONFIG"]).read())
        if m:
            return m.group(1)
    sys.exit("Set SONARR_API_KEY (Sonarr > Settings > General) or SONARR_CONFIG (path to its config.xml)")


def sonarr(method, path, body=None):
    code, raw = request(C["SONARR_URL"].rstrip("/") + "/api/v3" + path, data=body,
                        headers={"X-Api-Key": C["_KEY"]}, method=method)
    if code >= 400:
        raise SonarrError(f"Sonarr {method} {path}: HTTP {code} {raw[:200]!r}")
    return json.loads(raw or b"null")


# ---- AniList --------------------------------------------------------------
MEDIA_FIELDS = """
      id format status season seasonYear popularity genres
      startDate { year month }
      title { romaji english native }
      synonyms
      relations { edges { relationType node { id type } } }"""

QUERY = """
query ($page: Int, $season: MediaSeason, $year: Int, $status: MediaStatus, $formats: [MediaFormat], $country: CountryCode) {
  Page(page: $page, perPage: 50) {
    pageInfo { hasNextPage }
    media(type: ANIME, season: $season, seasonYear: $year, status: $status, format_in: $formats,
          countryOfOrigin: $country, isAdult: false, sort: POPULARITY_DESC) {%s
    }
  }
}""" % MEDIA_FIELDS

LIST_QUERY = """
query ($user: String, $status: [MediaListStatus]) {
  MediaListCollection(userName: $user, type: ANIME, status_in: $status) {
    lists { entries { media {%s
    } } }
  }
}""" % MEDIA_FIELDS


def anilist_post(query, variables, token=None):
    """POST to AniList, waiting out rate limits (HTTP 429)."""
    hdr = {"Authorization": f"Bearer {token}"} if token else None
    for _ in range(5):
        code, body = request("https://graphql.anilist.co", {"query": query, "variables": variables},
                             headers=hdr, method="POST", timeout=180)
        if code != 429:
            return code, body
        time.sleep(61)
    raise RuntimeError("AniList rate limit, giving up")


def anilist(variables):
    out, page = [], 1
    while True:
        code, body = anilist_post(QUERY, dict(variables, page=page))
        if code != 200:
            raise RuntimeError(f"AniList HTTP {code}: {body[:200]!r}")
        p = json.loads(body)["data"]["Page"]
        out += p["media"]
        if not p["pageInfo"]["hasNextPage"]:
            return out
        page += 1
        time.sleep(1)


def anilist_user_list(user, statuses, token=None):
    """A user's AniList anime list. Uses Sonarr's stored AniList token if there
    is one (needed for private lists); falls back to the public list."""
    for tok in ([token] if token else []) + [None]:
        code, body = anilist_post(LIST_QUERY, {"user": user, "status": statuses}, tok)
        if code == 200:
            d = json.loads(body)
            return [e["media"] for l in d["data"]["MediaListCollection"]["lists"] for e in l["entries"]]
        if tok and code in (400, 401):
            log(f"  AniList token for {user} not accepted (HTTP {code}), trying the public list")
            continue
        raise RuntimeError(f"AniList list {user}: HTTP {code} {body[:200]!r}")
    return []


def seasons_now():
    now = datetime.now()
    names = ["WINTER", "SPRING", "SUMMER", "FALL"]
    i, y = (now.month - 1) // 3, now.year
    return (names[i], y), (names[(i + 1) % 4], y + (1 if i == 3 else 0))


# ---- mapping --------------------------------------------------------------
def load_mapping():
    path = os.path.join(C["DATA_DIR"], "anime-list-full.json")
    fresh = os.path.exists(path) and time.time() - os.path.getmtime(path) < 20 * 3600
    if not fresh:
        try:
            code, body = request(MAPPING_URL, timeout=180)
            if code != 200:
                raise RuntimeError(f"HTTP {code}")
            json.loads(body)                                  # only keep it if it parses
            with open(path + ".tmp", "wb") as f:
                f.write(body)
            os.replace(path + ".tmp", path)
        except Exception as e:
            if not os.path.exists(path):
                raise
            log(f"warning: could not refresh mapping ({e}), using the cached copy")
    return {x["anilist_id"]: x["thetvdb_id"] for x in json.load(open(path))
            if x.get("anilist_id") and isinstance(x.get("thetvdb_id"), int)}


def norm(s):
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = re.sub(r"\(\d{4}\)", "", s)
    return re.sub(r"[^\w]+", "", s)


SEQUEL = re.compile(r"(\s*[:\-]\s.*$)|(\s+(season|cour|part)\s*\d+.*$)|(\s+\d+(st|nd|rd|th)\s+season.*$)|(\s+(ii|iii|iv|2|3|4)$)", re.I)
SOFT = re.compile(r"(\s+(season|cour|part)\s*\d+.*$)|(\s+\d+(st|nd|rd|th)\s+season.*$)|(\s+(ii|iii|iv)$)", re.I)


def raw_names(media):
    return [media["title"].get(k) for k in ("romaji", "english")] + list(media.get("synonyms") or [])


def soft_names(media):
    raw = raw_names(media)
    return ({norm(x) for x in raw} | {norm(SOFT.sub("", x or "")) for x in raw}) - {""}


def base_title(s):
    return SEQUEL.sub("", s or "").strip()


def lookup_by_title(media):
    raw = raw_names(media)
    names = ({norm(x) for x in raw} | {norm(base_title(x)) for x in raw}) - {""}
    year = (media.get("startDate") or {}).get("year") or media.get("seasonYear")
    main = media["title"].get("english") or media["title"]["romaji"]
    try:
        results = sonarr("GET", "/series/lookup?term=" + urllib.parse.quote(base_title(main)))
    except Exception:
        return None
    sequel = bool(SEQUEL.search(main))
    for r in results[:10]:
        titles = {norm(r.get("title"))} | {norm(a.get("title")) for a in r.get("alternateTitles") or []}
        if titles & names and r.get("tvdbId") and (sequel or not year or not r.get("year") or abs(r["year"] - year) <= 1):
            return r["tvdbId"]
    return None


# ---- import ---------------------------------------------------------------
class Importer:
    def __init__(self):
        self.dry = yes("DRY_RUN")
        self.mapping = load_mapping()
        series = sonarr("GET", "/series")
        self.existing = {s["tvdbId"] for s in series}
        self.titles = {}
        for s in series:
            for n in [s.get("title")] + [a.get("title") for a in s.get("alternateTitles") or []]:
                if norm(n):
                    self.titles[norm(n)] = s["title"]
        self.excluded = {x["tvdbId"] for x in sonarr("GET", "/importlistexclusion")}
        self.added_all = []

    def resolve(self, m):
        tvdb = self.mapping.get(m["id"])
        if not tvdb:                       # sequel not mapped yet: use the prequel's TVDB series
            for e in (m.get("relations") or {}).get("edges", []):
                if e["relationType"] in ("PREQUEL", "PARENT") and e["node"]["type"] == "ANIME":
                    tvdb = self.mapping.get(e["node"]["id"])
                    if tvdb:
                        break
        return tvdb or lookup_by_title(m)

    def process(self, label, media, opts):
        """opts: Sonarr settings to add with (profile id, root, type, tags, monitor, search...)."""
        added, unmapped, seen = [], [], set()
        n_have = n_excl = 0
        for m in sorted(media, key=lambda x: -(x.get("popularity") or 0)):
            name = m["title"].get("english") or m["title"]["romaji"]
            tvdb = self.resolve(m)
            if not tvdb:
                unmapped.append(f"{name} (anilist {m['id']})")
                continue
            if tvdb in seen:
                continue                   # e.g. two cours of one TVDB series
            seen.add(tvdb)
            if tvdb in self.existing:
                n_have += 1
                continue
            if tvdb in self.excluded:
                n_excl += 1
                continue
            same = [self.titles[n] for n in soft_names(m) if n in self.titles]
            if same:                       # Sonarr has it under another TVDB entry
                n_have += 1
                log(f"  skip  {name}: already in Sonarr as '{same[0]}' (other TVDB entry)")
                continue
            if self.dry:
                log(f"  WOULD ADD  {name}  (tvdb {tvdb}, {m['format']}, {(m['status'] or '').lower()})")
                added.append(name)
                continue
            try:
                found = sonarr("GET", f"/series/lookup?term=tvdb:{tvdb}")
                if not found:
                    unmapped.append(f"{name} (tvdb {tvdb} not found in Sonarr)")
                    continue
                s = found[0]
                s.update(qualityProfileId=opts["qualityProfileId"], rootFolderPath=opts["rootFolderPath"],
                         monitored=True, seasonFolder=opts["seasonFolder"], seriesType=opts["seriesType"],
                         tags=opts["tags"], monitorNewItems=opts["monitorNewItems"],
                         addOptions={"monitor": opts["monitor"],
                                     "searchForMissingEpisodes": opts["search"],
                                     "searchForCutoffUnmetEpisodes": False})
                sonarr("POST", "/series", s)
                log(f"  ADDED  {s['title']}  (tvdb {tvdb}, anilist {m['id']})")
                added.append(s["title"])
                self.existing.add(tvdb)
                for n in soft_names(m):
                    self.titles[n] = s["title"]
            except SonarrError as e:
                log(f"  ERROR adding {name} (tvdb {tvdb}): {e}")
        for u in unmapped:
            log(f"  no TVDB match yet: {u}")
        log(f"  {label}: {len(added)} {'would be ' if self.dry else ''}added, {n_have} already in Sonarr, "
            f"{n_excl} excluded, {len(unmapped)} not matched yet")
        self.added_all += added


def csv(key):
    return [x.strip() for x in C[key].split(",") if x.strip()]


def seasonal(imp):
    if not C["ROOT_FOLDER"] or not C["QUALITY_PROFILE"]:
        sys.exit("SEASONAL needs ROOT_FOLDER and QUALITY_PROFILE (or set SEASONAL=false)")
    skip_genres = {g.lower() for g in csv("SKIP_GENRES")}
    min_pop = int(C["MIN_POPULARITY"])
    cur, nxt = seasons_now()
    base = {"formats": csv("FORMATS"), "country": C["COUNTRY"]}
    media = {}
    for m in anilist(dict(base, season=cur[0], year=cur[1])):            # this season
        if m["status"] in ("RELEASING", "NOT_YET_RELEASED"):
            media[m["id"]] = m
    now = datetime.now()
    cutoff = now.year * 12 + now.month - int(C["LEFTOVER_MONTHS"])
    for m in anilist(dict(base, status="RELEASING")):                     # leftovers still airing
        sd = m.get("startDate") or {}
        if sd.get("year") and sd["year"] * 12 + (sd.get("month") or 1) >= cutoff:
            media[m["id"]] = m
    if yes("INCLUDE_NEXT_SEASON"):
        for m in anilist(dict(base, season=nxt[0], year=nxt[1])):        # next season, announced
            media[m["id"]] = m
    picked = [m for m in media.values()
              if (m.get("popularity") or 0) >= min_pop
              and not ({g.lower() for g in m.get("genres") or []} & skip_genres)]
    log(f"Seasonal (AniChart): {len(picked)} shows ({cur[0].title()} {cur[1]} airing"
        f"{f' + {nxt[0].title()} {nxt[1]} announced' if yes('INCLUDE_NEXT_SEASON') else ''})")
    profiles = {q["name"]: q["id"] for q in sonarr("GET", "/qualityprofile")}
    if C["QUALITY_PROFILE"] not in profiles:
        sys.exit(f"Quality profile '{C['QUALITY_PROFILE']}' not found in Sonarr. "
                 f"Available: {', '.join(profiles)}")
    tag_ids = []
    if not imp.dry:
        tags = {t["label"]: t["id"] for t in sonarr("GET", "/tag")}
        for tg in [x.lower() for x in csv("TAGS")]:
            if tg not in tags:
                tags[tg] = sonarr("POST", "/tag", {"label": tg})["id"]
            tag_ids.append(tags[tg])
    imp.process("Seasonal", picked, {
        "qualityProfileId": profiles[C["QUALITY_PROFILE"]], "rootFolderPath": C["ROOT_FOLDER"],
        "seasonFolder": yes("SEASON_FOLDER"), "seriesType": C["SERIES_TYPE"], "tags": tag_ids,
        "monitorNewItems": "all", "monitor": C["MONITOR"], "search": yes("SEARCH_ON_ADD")})


# Sonarr's AniList list checkboxes -> AniList statuses
LIST_STATUS = {"importCurrent": "CURRENT", "importPlanning": "PLANNING", "importCompleted": "COMPLETED",
               "importDropped": "DROPPED", "importPaused": "PAUSED", "importRepeating": "REPEATING"}
MEDIA_STATUS = {"importFinished": "FINISHED", "importReleasing": "RELEASING",
                "importUnreleased": "NOT_YET_RELEASED", "importCancelled": "CANCELLED",
                "importHiatus": "HIATUS"}


def user_lists(imp):
    """AniList lists set up in Sonarr (Settings > Import Lists) whose name
    contains the marker. All settings come from Sonarr, so they stay editable
    in the Sonarr UI."""
    marker = C["LIST_MARKER"].lower()
    preview_all = imp.dry and yes("PREVIEW_ALL_LISTS")
    skip_formats = set(csv("LIST_SKIP_FORMATS"))
    for l in sonarr("GET", "/importlist"):
        if l["implementation"] != "AniListImport":
            continue
        marked = marker in l["name"].lower()
        if not marked and not preview_all:
            continue
        f = {x["name"]: x.get("value") for x in l["fields"]}
        user = f.get("username")
        statuses = [v for k, v in LIST_STATUS.items() if f.get(k)]
        wanted = {v for k, v in MEDIA_STATUS.items() if f.get(k)}
        if not user or not statuses:
            log(f"List '{l['name']}': no username or no list status ticked, skipped")
            continue
        media = [m for m in anilist_user_list(user, statuses, f.get("accessToken"))
                 if m["status"] in wanted and m["format"] not in skip_formats]
        log(f"List '{l['name']}' (AniList {user}: {', '.join(s.lower() for s in statuses)}): {len(media)} shows"
            + ("" if marked else "  [preview only, list not marked]"))
        if l.get("enableAutomaticAdd") and marked:
            log("  note: Sonarr's own 'Enable Automatic Add' is still on for this list; "
                "turn it off so only this script handles it")
        imp.process(f"List '{l['name']}'", media, {
            "qualityProfileId": l["qualityProfileId"], "rootFolderPath": l["rootFolderPath"],
            "seasonFolder": l["seasonFolder"], "seriesType": l["seriesType"], "tags": l["tags"],
            "monitorNewItems": l.get("monitorNewItems") or "all", "monitor": l["shouldMonitor"],
            "search": bool(l.get("searchForMissingEpisodes"))})


def main():
    global C, LOG
    ap = argparse.ArgumentParser(description="Add AniList seasonal anime and AniList lists to Sonarr.")
    ap.add_argument("--config", "-c", help="config file with KEY=VALUE lines")
    ap.add_argument("--dry-run", "-n", action="store_true", help="only show what would be added")
    a = ap.parse_args()
    C = load_config(a.config)
    if a.dry_run:
        C["DRY_RUN"] = "true"
    C["DATA_DIR"] = os.path.expanduser(C["DATA_DIR"] or os.path.join(
        os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "anichart-sonarr"))
    os.makedirs(C["DATA_DIR"], exist_ok=True)
    LOG = open(os.path.join(C["DATA_DIR"], "anichart-sonarr.log"), "a")
    C["_KEY"] = sonarr_key()
    dry = yes("DRY_RUN")
    log(f"=== run start{' (DRY RUN, nothing is added)' if dry else ''}")
    try:
        imp = Importer()
        if yes("SEASONAL"):
            seasonal(imp)
        user_lists(imp)
        log(f"=== done: {len(imp.added_all)} {'would be ' if dry else ''}added in total")
        if imp.added_all and not dry:
            notify(f"AniChart: added {len(imp.added_all)} show(s) to Sonarr", ", ".join(imp.added_all)[:900])
    except Exception as e:
        log(f"ERROR: {e!r}")
        if not dry:
            notify("AniChart import failed", repr(e)[:500], "warning")
        sys.exit(1)


if __name__ == "__main__":
    main()
