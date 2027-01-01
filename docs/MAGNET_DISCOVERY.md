# Magnet discovery: reviewed open-media sources, Stremio addons and the host's own indexers

Owner decision, 28 December 2026 (#10379): restore reviewed authorised sources alongside host-installed Stremio addons, superseding the addon-only restriction of 26 December. Initial restoration: WebTorrent’s four pinned Blender open films. Internet Archive and additional reviewed providers require separate licence-aware qualification.

## Addons

The host installs an addon by pasting its install link (`https://…/manifest.json` or `stremio://…`) at the top of Magnet settings. The manifest is fetched once through the qualified curl and only a few facts are kept (`stremio-addons.json`): its name, which catalogues answer a title search, and which types and id prefixes its stream resource serves. A fresh install has one addon, Cinemeta (Stremio's own metadata addon); it names titles and serves no streams. A saved list is authoritative, even when empty. At most 16 addons; each can be switched off, removed or tested. **Test** asks the addon for its manifest again and says plainly whether it answered; a good answer refreshes what is kept and a bad one changes nothing.

Only public HTTPS addresses on the default port are accepted: no credentials, query or fragment, no private or local names. Syntax validation is not an egress boundary; isolation is still the qualified launcher's job.

An install link can carry its owner's own key. Addresses are therefore host-only: they appear in the host settings reply and nowhere else, and the row a guest sees names the addon, never its address. SmoothCast does not choose or check what an addon lists; the settings text says so.

## Indexers

Owner decision, 29 December 2026 (#10479): a host can connect their own indexers again, reversing the addon-only part of the 26 December decision (#9462). The rest of it stands: SmoothCast ships knowing no indexer, site list or managed tracker list.

Owner decision, 1 January 2027 (#10779): the host's own Prowlarr on the SmoothCast computer is connected automatically. This changes the earlier rule of no automatic enrolment (30 December 2026, #10479) for that one case only. SmoothCast still does not scan the network, download Prowlarr, or choose or add torrent sites.

**Prowlarr on this computer** (`src/prowlarr_local.py`). The port, the path ("URL base") and the key come from Prowlarr's own `config.xml`, in the folders its wiki documents: `%ProgramData%\Prowlarr`; `~/Library/Application Support/Prowlarr` or `~/.config/Prowlarr` on macOS; `$XDG_CONFIG_HOME/Prowlarr`, `~/.config/Prowlarr` or `/var/lib/prowlarr` on Linux. A folder moved with `-data` is not searched for.

- **Reading.** Only that file, as the user SmoothCast runs as, up to 64 KiB, no links, with the parser that refuses document types and entities. Its text is not trusted, because on Windows any user may edit it: it can only give a port, a path and a key for `localhost`, and they pass the same checks as typed ones. The bind address is ignored.
- **Connecting** uses "Test and save", so nothing is kept unless Prowlarr answered and has a torrent site. An entry typed for this computer is the same one, not a second. A new key or port replaces the old only once it has answered.
- **When.** When the Settings page comes into view, when the host presses a button, and every 15 minutes. While all is well the slow check reads the file and asks Prowlarr nothing.
- **Off and removed stick.** `private-indexers/automatic.json` holds the entry's number and whether the host removed it, no key or address. It is written before the entry goes. If it cannot be read, nothing is connected.
- **Without a readable file** (a container, a tightened folder) Prowlarr is recognised by its sign-in page at `localhost:9696`, without sending a key, and the page asks only for the key. The page cannot choose where that key is sent.

**Prowlarr** (owner request, 30 December 2026) needs only the address the browser shows and the API key. `src/prowlarr.py` reads the sites from `GET /api/v1/indexer`, keeps their number, name and capabilities and drops the rest, because that answer also holds each site's sign-in settings. Each ticked site is then asked at `/{id}/api`. The key goes in the `X-Api-Key` header, never in a URL. Prowlarr's own `/api/v1/search` is not used: it answers a failed site with an empty list.

A host can have 8 connections, and one search asks at most 16 sites across all of them. Saving ticks as many as there is room for, the page says how many are not asked, and ticking more is refused. **Test** reads the list again and keeps the choices already made. Each site rests on its own after a fault.

**Jackett or another app** is the second choice: a Torznab address for one site. Torrents only: Usenet (NZB) results from a mixed indexer are left out, and so are console, PC and adult categories. **Test and save** asks for its capabilities first and saves only if it answers; the modes, parameters and categories it lists are the only ones used. At most eight. The list, with the keys, is `private-indexers/indexers.json` in the state folder: folder 0700, file 0600, refused if anyone else can read it. The key is write-only and goes only to the address it was entered for: a different scheme, host or port needs it typed again.

- **Where it may be.** Plain http only for loopback and private addresses, with a note on a home network address that the key is sent without encryption; `localhost` must really be this computer. Internet addresses need https. Every address a name resolves to is checked, then the connection's own far end. Tailscale addresses (100.64.0.0/10 and fd7a:115c:a1e0::/48) are accepted, http included, with a note (owner decision, 30 December 2026); a `.ts.net` name only if every address it has is one of them. Link-local and cloud metadata addresses are refused.
- **One request.** No redirect is followed. Time, bytes, elements, depth and results are bounded while reading. A document type or entity is refused. `<error>` with HTTP 200 is a failure. Every message is ours: nothing from the server or the request is repeated.
- **Resting.** A failing indexer is left alone for 30 seconds, doubling to 15 minutes, or as long as `Retry-After` asks (at most an hour). The waiting search, not only the request, counts one that outran its time, and a stuck one is not asked again (#9771). A shorter wait never cuts a longer one (#9927), and each outcome is one locked change (#9931).
- **Who sees what.** Everyone who may search sees titles and sizes, labelled "Indexer". The name, address, key and links stay on the host.
- **A result with only a .torrent link** gets an opaque name. The file is read from the indexer itself when someone picks the result, then goes through the same check as an uploaded .torrent. Links to any other place are left out.

`tests/fixtures/torznab_real` holds replies recorded from real Jackett and Prowlarr servers.

## A search

A magnet search follows Stremio's order. Catalogue addons are asked `/catalog/{type}/{id}/search={query}.json`; the exact title matches (at most three) are then put to every stream addon that serves them as `/stream/{type}/{id}.json`, with `:{season}:{episode}` for a show (the first episode when the search names none, which is also where season packs are listed). A search that is an IMDb id (`tt…`) skips the catalogue step. Only streams with an `infoHash` become Find rows; direct, YouTube and external streams are ignored.

With no stream addon installed, applicable reviewed open-film queries run through the qualified HTTPS worker. A nonmatching query reports no reviewed built-in match and no enabled stream addon, without contacting an arbitrary provider. Exact pinned infohashes and supported media metadata must authenticate before a row appears; failure is incomplete, not empty. The host also gets an **Open Addons settings** link under the message; guests do not receive configuration links or addon URLs. Setup state clears on a new query or retry. Search transport and download-worker readiness remain distinct. A source failing never discards a successful source's rows: the answer is marked incomplete, the page says so, and it is not replayed from memory. When no addon answers, that is an error, not an empty result. A complete answer is remembered for ten minutes per query, settings and addon list; a streamed search shows what is remembered and asks again. One magnet search runs at a time; a second is told to try again shortly.

Bounds: 20 seconds for the whole search, 1 MiB per catalogue answer, 2 MiB per stream answer, 100 rows, then the host's result limit (1 to 50).

## Seeds, trackers and files

Seed honesty is unchanged (`find_schema`): a count an addon reports is not a measured one. It is never stored as `seeders`: it travels as `reported_seeders`, orders the rows, and is shown as "N seeds (reported by addon)". A count this computer measures itself by scraping the owner's HTTPS trackers replaces it and is shown as "N seeds (tracker-reported)"; only a measured count ranks.

The owner's own announce trackers ("My trackers", up to 100) are given to every download, best measured first. A stream's `tracker:` sources are validated like any tracker and follow the owner's, up to 40 in all beyond the owner's own. DHT is a host switch, on by default. Guest-supplied tracker and webseed parameters are still discarded.

A stream's `fileIdx` is a hint for which file of a pack to take: it is used only when that file is supported media that passed the same checks, otherwise the largest media file is taken as before. Stream hints are held in memory only and are forgotten when the addon list changes.

## Settings

**Torrent sources and trackers** is one page in two groups. *Where results come from* holds Prowlarr and other indexers, add-ons, the reviewed open films and the maximum number of results; *How downloads find people* holds trackers (with the measured order of use) and DHT. Each says what it does, its state, and has a Test button. A line at the top says what is set up and what is missing. The DHT test sends one ping to the network's usual entry point: it shows that this computer can reach the DHT, not that a torrent has people on it. Open films are on by default; switched off, webtorrent.io is never asked and coverage says `switched_off`. List and automatic search switches sit below them. `magnet-discovery.json` holds `dht`, `webtorrent`, `result_limit` and `trackers`; a file saved by an older build keeps those, including an earlier choice to switch WebTorrent off, and its other catalogue switches are ignored. `magnet-trackers.json` holds the measurements of the owner's trackers; the managed list an older build kept there is dropped on the next write.

## Not done

Direct (`url`) streams are not offered. When a search names a show, **Season** and **Episode** pickers appear above the results: choose one and press **Find episode**. The list comes from the catalogue addon that named the show. Typing `S01E02` works too. Free disk space on the SmoothCast computer is the only download size limit.

Hybrid streaming relays reviewed publisher results on the request thread while addons are still answering, with one shared deduplicated fresh-result cap. Publisher failures are identified separately in partial coverage; no partial response is stored as a complete query result.

Final search responses now include `magnet_coverage` with fixed provider-family keys `webtorrent`, `addons` and, once the host has an indexer switched on, `indexers`: `searched`, `partial`, `incomplete`, `cached`, `not_searched`, `not_applicable`, `not_configured`, `switched_off`, `no_title_lookup`, `no_torrent_lookup` or `no_torrents`. For addons, `searched` and `no_torrents` mean a torrent list was asked for and answered; `no_title_lookup` (no enabled addon can look the title up), `not_applicable` (no title matched) and `no_torrent_lookup` (no enabled addon lists torrents for that type or id) mean none was asked. These describe this query, not ongoing provider health or peer availability. Cached answers are explicitly marked cached; a source that was not searched keeps the reason it was found with. `indexers` can also be `resting`. No addon or indexer URL, key or query history is exposed. Metadata-only error fallback and retained answers preserve known coverage. Find shows compact source coverage on empty or partial searches and includes it in the accessible status for successful searches. A host's reply also carries `addon_attempts`: how many addons are on, and how many title lookups and torrent lists this search asked for and got answered. Find shows them, with the next step, under an empty or incomplete search. `indexer_report` counts how many torrent sites were enabled, asked, answered, failed and resting. A guest's reply never has either.

Reviewed built-in publisher failures use per-identity, in-memory retry backoff (15, 30, 60, then 120 seconds maximum). A subsequent eligible search retries automatically when the cooldown expires; successful metainfo authentication resets it. Cooldown skips remain incomplete, never complete empty responses. Cancellation is not a provider failure, unrelated identities and addons remain independent, and no search history or retry state is stored on disk.
