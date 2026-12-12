# Cache lifecycle

Tavern keeps metadata and media below the platform cache directory (`$XDG_CACHE_HOME/tavern` on Linux). Tavern clears the directory when the cache schema changes.

- Tavern refreshes catalogs after 12 hours, curation after 6 hours, and tap metadata after 24 hours.
- The background refresh replaces the catalogs after 4 hours. It examines the age every 2 hours.
- The file `src/cache_policy.py` contains the times for the cache files.
- Version history has a 24-hour TTL. Tavern keeps the last good Doctor report for one hour,
  in memory and in `state.db`. The hour continues after a restart.
  Run Again forces a new check, and failed checks do not renew the cache.
- Stale catalog data remains usable while Tavern refreshes it or the machine is offline.
- JSON writes are atomic. Tavern removes corrupt JSON and does not parse it as an empty catalog.
- Reads update access time. When the cache is larger than the 256 MiB quota, eviction removes the least recently used files first.
- Tavern checks paths before reads, writes, eviction, or cache reset. Operations cannot escape Tavern's directory.

## State database

Tavern also keeps a SQLite database, `state.db`, in the same directory. The file `src/state_db.py` controls it.

- `state.db` keeps a compressed copy of the formula and cask catalogs. Tavern reads a catalog from `state.db` first. If `state.db` has no copy, Tavern reads the JSON file and copies it into `state.db`. A catalog save writes to both.
- `state.db` keeps the installed, outdated, and pinned lists from the last `brew` scan. At start, Tavern shows these lists before `brew` returns new lists. On the first start, Tavern waits for `brew`.
- `state.db` keeps the last good Doctor report.
- If a row has corrupt data, Tavern deletes the row. Then it gets the data from the JSON file or from `brew`.

## Clear Cache

Preferences shows the current cache size and offers **Clear Cache**. A cache reset affects only downloaded metadata, images, and `state.db`. It never uninstalls packages or removes Homebrew state.

Clear Cache deletes `state.db`, but the open connection continues to use the deleted file until Tavern stops (#398). Restart Tavern after Clear Cache to start with an empty cache.
