# Public media discovery sources

Reviewed 2026-12-05. This registry separates title search from BitTorrent peer discovery. A public listing is not a licence or proof of working downloads. Do not automatically import arbitrary indexes or tracker URLs into the trusted fetch path.

| Source | Discovery interface | Status |
| --- | --- | --- |
| Internet Archive | https://archive.org/advancedsearch.php and canonical item torrent metadata | Shipped. Explicit recognised licence URL, bounded results, authenticated infohash and safe media selection. |
| WebTorrent | https://webtorrent.io/free-torrents; upstream https://github.com/webtorrent/webtorrent/blob/master/docs/free-torrents.md | Shipped pinned Blender film titles and hashes. Include all four films. The WIRED compilation is excluded: different licences and multi-track semantics need separate support. |
| Public Domain Torrents | https://www.publicdomaintorrents.info/nshowcat.html?category=ALL | Candidate. The catalogue was reachable, but a linked HTTPS download endpoint could not be verified. Rights claims vary by jurisdiction. Require qualified fetch, explicit rights provenance, and actual torrent fixture before enabling. |
| Wikimedia Commons | https://commons.wikimedia.org/wiki/Commons:Video | Candidate for direct media acquisition, not a magnet index. Require fixed-origin MediaWiki API search, per-file licence and verified download origin. |
| Openverse | https://api.openverse.org/v1/ | Candidate for licensed audio discovery. External media hosts must be individually qualified; do not fetch arbitrary returned URLs. |
| Academic Torrents | https://dev.academictorrents.com/docs/searching.html | Documented RSS/infohash interface, primarily research datasets; not enabled for the media queue. |

Peer discovery is separate: bundled announce defaults and managed tracker book in magnet_sources.py and tracker_book.py. Trackers learn the requesting IP and selected infohash; they cannot perform arbitrary title searches.

## Acceptance for a new adapter

- Stable documented API or tightly bounded reviewed publisher catalogue; no arbitrary URL fetch, redirects outside the qualified sandbox, or guest-provided tracker configuration.
- Preserve title, provider, item identity, licence claim and source page. Reject unsafe/unsupported payloads and incompatible editions; do not invent seed counts.
- Pin publisher infohash where available and authenticate torrent metadata before offering it to the user. Preserve existing download authorisation, storage reservation and media validation.
- Independent provider health/cooldown, cancellation, query/session fences and bounded result merging. No provider failure should discard successful results from another provider.
- Offline fixtures covering successful query, malformed response, identity mismatch, timeout, cancellation, duplicates and licence handling. Native isolated-worker smoke test before describing a source as qualified.
