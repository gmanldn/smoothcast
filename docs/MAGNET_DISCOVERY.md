# Magnet discovery: reviewed open-media sources and Stremio addons

Owner decision, 28 December 2026 (#10379): restore reviewed authorised sources alongside host-installed Stremio addons, superseding the addon-only restriction of 26 December. Initial restoration: WebTorrent’s four pinned Blender open films. Internet Archive and additional reviewed providers require separate licence-aware qualification.

## Addons

The host installs an addon by pasting its install link (`https://…/manifest.json` or `stremio://…`) at the top of Magnet settings. The manifest is fetched once through the qualified curl and only a few facts are kept (`stremio-addons.json`): its name, which catalogues answer a title search, and which types and id prefixes its stream resource serves. A fresh install has one addon, Cinemeta (Stremio's own metadata addon); it names titles and serves no streams. A saved list is authoritative, even when empty. At most 16 addons; each can be switched off, removed or tested. **Test** asks the addon for its manifest again and says plainly whether it answered; a good answer refreshes what is kept and a bad one changes nothing.

Only public HTTPS addresses on the default port are accepted: no credentials, query or fragment, no private or local names. Syntax validation is not an egress boundary; isolation is still the qualified launcher's job.

An install link can carry its owner's own key. Addresses are therefore host-only: they appear in the host settings reply and nowhere else, and the row a guest sees names the addon, never its address. SmoothCast does not choose or check what an addon lists; the settings text says so.

## A search

A magnet search follows Stremio's order. Catalogue addons are asked `/catalog/{type}/{id}/search={query}.json`; the exact title matches (at most three) are then put to every stream addon that serves them as `/stream/{type}/{id}.json`, with `:{season}:{episode}` for a show (the first episode when the search names none, which is also where season packs are listed). A search that is an IMDb id (`tt…`) skips the catalogue step. Only streams with an `infoHash` become Find rows; direct, YouTube and external streams are ignored.

With no stream addon installed, applicable reviewed open-film queries run through the qualified HTTPS worker. A nonmatching query reports no reviewed built-in match and no enabled stream addon, without contacting an arbitrary provider. Exact pinned infohashes and supported media metadata must authenticate before a row appears; failure is incomplete, not empty. The host also gets an **Open Addons settings** link under the message; guests do not receive configuration links or addon URLs. Setup state clears on a new query or retry. Search transport and download-worker readiness remain distinct. A source failing never discards a successful source's rows: the answer is marked incomplete, the page says so, and it is not replayed from memory. When no addon answers, that is an error, not an empty result. A complete answer is remembered for ten minutes per query, settings and addon list; a streamed search shows what is remembered and asks again. One magnet search runs at a time; a second is told to try again shortly.

Bounds: 20 seconds for the whole search, 1 MiB per catalogue answer, 2 MiB per stream answer, 100 rows, then the host's result limit (1 to 50).

## Seeds, trackers and files

Seed honesty is unchanged (`find_schema`): a count an addon reports is not a measured one. It is never stored as `seeders`: it travels as `reported_seeders`, orders the rows, and is shown as "N seeds (reported by addon)". A count this computer measures itself by scraping the owner's HTTPS trackers replaces it and is shown as "N seeds (tracker-reported)"; only a measured count ranks.

The owner's own announce trackers ("My trackers", up to 100) are given to every download, best measured first. A stream's `tracker:` sources are validated like any tracker and follow the owner's, up to 40 in all beyond the owner's own. DHT is a host switch, on by default. Guest-supplied tracker and webseed parameters are still discarded.

A stream's `fileIdx` is a hint for which file of a pack to take: it is used only when that file is supported media that passed the same checks, otherwise the largest media file is taken as before. Stream hints are held in memory only and are forgotten when the addon list changes.

## Settings

Magnet settings have five parts: Addons, My trackers (with the measured order of use), reviewed open films, DHT, and the maximum number of results. Open films are on by default; switched off, webtorrent.io is never asked and coverage says `switched_off`. List and automatic search switches sit below them. `magnet-discovery.json` holds `dht`, `webtorrent`, `result_limit` and `trackers`; a file saved by an older build keeps those, including an earlier choice to switch WebTorrent off, and its other catalogue switches are ignored. `magnet-trackers.json` holds the measurements of the owner's trackers; the managed list an older build kept there is dropped on the next write.

## Not done

Direct (`url`) streams are not offered. When a search names a show, **Season** and **Episode** pickers appear above the results: choose one and press **Find episode**. The list comes from the catalogue addon that named the show. Typing `S01E02` works too. Free disk space on the SmoothCast computer is the only download size limit.

Hybrid streaming relays reviewed publisher results on the request thread while addons are still answering, with one shared deduplicated fresh-result cap. Publisher failures are identified separately in partial coverage; no partial response is stored as a complete query result.

Final search responses now include `magnet_coverage` with fixed provider-family keys `webtorrent` and `addons`: `searched`, `partial`, `incomplete`, `cached`, `not_searched`, `not_applicable`, `not_configured`, `switched_off`, `no_title_lookup`, `no_torrent_lookup` or `no_torrents`. For addons, `searched` and `no_torrents` mean a torrent list was asked for and answered; `no_title_lookup` (no enabled addon can look the title up), `not_applicable` (no title matched) and `no_torrent_lookup` (no enabled addon lists torrents for that type or id) mean none was asked. These describe this query, not ongoing provider health or peer availability. Cached answers are explicitly marked cached; a source that was not searched keeps the reason it was found with. No addon URL, key or query history is exposed. Metadata-only error fallback and retained answers preserve known coverage. Find shows compact source coverage on empty or partial searches and includes it in the accessible status for successful searches. A host's reply also carries `addon_attempts`: how many addons are on, and how many title lookups and torrent lists this search asked for and got answered. Find shows them, with the next step, under an empty or incomplete search; a guest's reply never has them.

Reviewed built-in publisher failures use per-identity, in-memory retry backoff (15, 30, 60, then 120 seconds maximum). A subsequent eligible search retries automatically when the cooldown expires; successful metainfo authentication resets it. Cooldown skips remain incomplete, never complete empty responses. Cancellation is not a provider failure, unrelated identities and addons remain independent, and no search history or retry state is stored on disk.
