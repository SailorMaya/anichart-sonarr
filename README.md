# anichart-sonarr

Adds the current anime season from [AniList](https://anilist.co) (what [AniChart](https://anichart.net) shows) to [Sonarr](https://sonarr.tv), and can also import your own AniList lists. It's a single Python script with no dependencies, meant to run daily.

## Why

Sonarr has two built-in ways to follow seasonal anime, and both kept breaking:

- **Trakt lists** keep losing their login token, so they silently stop adding anything until you reconnect.
- **Sonarr's AniList list** looks up new shows by AniList ID through Sonarr's metadata server, which often fails with HTTP 500 for brand-new shows. Those are exactly the ones you want.

This script works around both. It reads AniList directly, matches the shows to TVDB itself, and adds them through Sonarr's API.

## What it does

**Seasonal list.** Every run, it collects from AniList:

- the current season's shows that are airing or about to air
- shows from earlier seasons that are still airing, if they started recently (default: within 15 months)
- next season's announced shows, so they're in Sonarr before episode 1 (optional)

It filters them by format (TV, TV short, ONA), country (Japan), popularity (to skip obscure shorts) and genres you choose, and adds them all with one set of Sonarr settings: root folder, quality profile, monitoring, tags and so on.

**Your AniList lists (optional).** Set up a normal "AniList List" in Sonarr (*Settings → Import Lists*) and put `[script]` in its name. The script then imports that list instead of Sonarr, using all the settings from that list in Sonarr's UI: AniList user, which list statuses (watching, planning, …), root folder, profile, monitoring, tags and search on add. If Sonarr has an AniList login for the list, private lists work too. Turn off the list's own **Enable Automatic Add** so Sonarr's failing lookup doesn't run as well.

**Matching AniList to TVDB**, in this order:

1. the community mapping from [Fribb/anime-lists](https://github.com/Fribb/anime-lists), downloaded and cached for 20 hours
2. for a new season that isn't mapped yet, the mapping of its prequel or parent show (Sonarr keeps all seasons in one TVDB series)
3. a Sonarr title search, accepting only an exact title match from the right year

**Safe by design:**

- It only ever **adds**; nothing is removed or changed in Sonarr.
- It skips shows Sonarr already has, shows Sonarr has under a different TVDB entry (matched by title), and anything on Sonarr's **import list exclusions**. Deleting a show and adding it to exclusions keeps it from coming back.
- `--dry-run` shows what it would add without touching Sonarr.
- Shows it can't match yet are listed in the log. They're usually picked up on a later run once the mapping catches up.

Example output:

```
=== run start (DRY RUN, nothing is added)
Seasonal (AniChart): 91 shows (Fall 2026 airing + Winter 2027 announced)
  WOULD ADD  Nabe ni Dangan wo Ukenagara  (tvdb 479651, TV, not_yet_released)
  no TVDB match yet: Historié (anilist 205130)
  Seasonal: 2 would be added, 69 already in Sonarr, 5 excluded, 15 not matched yet
=== done: 2 would be added in total
```

## Requirements

- Python 3.8 or newer. It uses only the standard library.
- Sonarr v4 (API v3) and its API key
- If your Python has no SSL support, as on Unraid, it uses `curl` for HTTPS instead, automatically.

## Setup

1. Get the script and make a config:

   ```sh
   git clone https://github.com/SailorMaya/anichart-sonarr.git
   cd anichart-sonarr
   cp anichart-sonarr.conf.example anichart-sonarr.conf
   ```

2. Edit `anichart-sonarr.conf`. At minimum, set:
   - `SONARR_URL`
   - `SONARR_API_KEY`, found in Sonarr under *Settings → General*
   - `ROOT_FOLDER`, which must be one of Sonarr's root folders
   - `QUALITY_PROFILE`, the profile's name exactly as Sonarr shows it

   Every option is explained in the example file. Any option can also be set as an environment variable with the same name, which overrides the file.

3. Do a dry run and check the output:

   ```sh
   ./anichart-sonarr.py --config anichart-sonarr.conf --dry-run
   ```

   To preview your AniList lists before marking them, also set `PREVIEW_ALL_LISTS=true`.

4. When you're happy with it, set `DRY_RUN=false` and schedule it to run daily (see below).

The log and the mapping cache go to `~/.cache/anichart-sonarr/`, or to `DATA_DIR` if you set it.

## Running it daily

**systemd user timer:** copy `examples/anichart-sonarr.service` and `.timer` to `~/.config/systemd/user/`, adjust the paths, then:

```sh
systemctl --user enable --now anichart-sonarr.timer
```

**cron:**

```cron
30 6 * * * /path/to/anichart-sonarr.py --config /path/to/anichart-sonarr.conf
```

**Unraid (User Scripts plugin):** put the script and your config in `/mnt/user/appdata/anichart-sonarr/`. Then add a new user script with the contents of `examples/unraid-user-script.sh` and schedule it *Daily*. On Unraid you can use `SONARR_CONFIG=/mnt/user/appdata/sonarr/config.xml` instead of copying the API key. When something is added or a run fails, you get an Unraid notification.

**Docker (no Python on the host):**

```sh
docker run --rm -v "$PWD:/app" python:3-alpine \
  python /app/anichart-sonarr.py --config /app/anichart-sonarr.conf
```

## Good to know

- **Monitoring:** with `MONITOR=future` (the default), only episodes that haven't aired yet are monitored. A show added mid-season won't grab its earlier episodes unless you use `all` or `missing` and `SEARCH_ON_ADD=true`.
- **Series type:** `SERIES_TYPE=standard` follows TVDB's season numbering, which is what most indexers use for seasonal releases. Use `anime` if you prefer absolute episode numbers.
- **AniList rate limits:** when AniList rate-limits it, the script waits a minute and retries. A normal run makes about 10 requests.
- **No AniList account needed** for the seasonal list; it's public data. For private lists, the script uses the AniList login stored in Sonarr's list settings.

## Credits

Made by [SailorMaya](https://github.com/SailorMaya) together with [Claude](https://claude.com/claude-code) (Anthropic), which wrote much of the code. AniList-to-TVDB mapping data comes from [Fribb/anime-lists](https://github.com/Fribb/anime-lists).

## License

[MIT](LICENSE)
