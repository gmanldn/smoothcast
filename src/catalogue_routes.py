"""Fixed catalogue routes and the reply envelope each one must have.

Pure checks only: no DNS, sockets or cache. ``catalogue_https`` owns transport.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit


def _title(value):
    return (isinstance(value, str) and 1 <= len(value.strip()) <= 200
            and all(c.isprintable() and c not in "/\\:@" for c in value))


def _popular_prefix(params):
    """Completion's one optional sort: plain folded words, last one a prefix (#8927)."""
    words = params["gsrsearch"].removesuffix("* haswbstatement:P31=Q11424")
    return (params["gsrsort"] == "incoming_links_desc" and words != params["gsrsearch"]
            and words == words.casefold() and _title(words)
            and bool(re.fullmatch(r"[^\W_]+(?: [^\W_]+)*", words)))


def _integer(value, maximum):
    return bool(re.fullmatch(r"[0-9]{1,9}", value) and int(value) <= maximum)


def _wikidata_search(value):
    film = " haswbstatement:P31=Q11424"
    human = " haswbstatement:P31=Q5"
    if value.endswith(human):
        # Generated, bounded name tokens only; never allow extra operators.
        name = value.removesuffix(human)
        return bool(re.fullmatch(r"[^\W_]+~?(?: [^\W_]+~?){1,2}", name)
                    and name == name.casefold() and _title(name))
    if re.fullmatch(r"haswbstatement:P31=Q11424 haswbstatement:P161=Q[1-9]\d{0,11}", value):
        return True
    return value.endswith(film) and _title(value.removesuffix(film))


def endpoint(url):
    """Validate the complete generated route and all parameters before DNS."""
    if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 33 for c in url):
        raise ValueError("invalid catalogue URL")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.fragment:
        raise ValueError("invalid catalogue scheme")
    host, path = parts.netloc, parts.path
    raw = parse_qs(parts.query, strict_parsing=True, max_num_fields=10, keep_blank_values=True)
    if any(len(values) != 1 for values in raw.values()):
        raise ValueError("duplicate catalogue parameter")
    params = {key: values[0] for key, values in raw.items()}
    valid = False
    if host == "itunes.apple.com" and path == "/search":
        shape = (params.get("media"), params.get("entity"), params.get("limit"))
        valid = ((set(params) == {"term", "media", "entity", "limit"}
                  or (set(params) == {"term", "media", "entity", "limit", "country"}
                      and params["country"] == "GB"))
                 and _title(params["term"]) and shape in {
                     ("movie", "movie", "50"), ("music", "song", "50"),
                     ("ebook", "ebook", "50"), ("audiobook", "audiobook", "50")})
    elif host == "api.tvmaze.com" and path == "/search/shows":
        valid = set(params) == {"q"} and _title(params["q"])
    elif host == "api.tvmaze.com" and re.fullmatch(r"/shows/[1-9]\d{0,8}/episodebynumber", path):
        valid = (set(params) == {"season", "number"}
                 and _integer(params["season"], 99) and _integer(params["number"], 999)
                 and int(params["number"]) > 0)
    elif host == "www.wikidata.org" and path == "/w/api.php":
        if params.get("action") == "query":
            valid = (set(params) - {"gsrsort"} == {"format", "action", "generator", "gsrsearch", "gsrlimit",
                                     "prop", "ppprop", "wbetterms", "wbetlanguage"}
                     and params["format"] == "json" and params["generator"] == "search"
                     and (_popular_prefix(params) if "gsrsort" in params
                          else _wikidata_search(params["gsrsearch"]))
                     and params["gsrlimit"] == "20" and params["prop"] == "entityterms|pageprops"
                     and params["ppprop"] == "wb-sitelinks"
                     and params["wbetterms"] == "label|description" and params["wbetlanguage"] in ("en", "mul"))
        elif params.get("action") == "wbsearchentities":
            valid = (set(params) == {"format", "action", "search", "language", "type", "limit"}
                     and params["format"] == "json" and _title(params["search"])
                     and params["language"] == "en" and params["type"] == "item"
                     and params["limit"] == "20")
        elif params.get("action") == "wbgetentities":
            valid = (set(params) == {"format", "action", "ids", "props", "languages"}
                     and params["format"] == "json" and params["languages"] in ("en", "en|mul")
                     and params["props"] == "claims|labels|aliases"
                     and bool(re.fullmatch(r"Q[1-9]\d{0,11}(?:\|Q[1-9]\d{0,11}){0,4}", params["ids"])))
    elif host == "commons.wikimedia.org" and path == "/w/api.php":
        from wikimedia_duration import commons_filename
        title = params.get("titles", "")
        valid = (set(params) == {"format", "action", "titles", "prop", "iiprop", "iiextmetadatafilter"}
                 and params["format"] == "json" and params["action"] == "query"
                 and title.startswith("File:") and commons_filename(title[5:]) is not None
                 and params["prop"] == "imageinfo" and params["iiprop"] == "url|size|mime|extmetadata"
                 and params["iiextmetadatafilter"] == "LicenseShortName|AttributionRequired")
    if not valid:
        raise ValueError("catalogue endpoint not allowed")
    return host, path + "?" + parts.query


def shareable_response(url, result):
    """Only cache complete-looking envelopes, not provider errors or identities.

    The consumer still validates the individual records and their relevance.
    """
    if isinstance(result, dict) and ("error" in result or "errors" in result
                                     or "errorMessage" in result):
        return False
    parts = urlsplit(url)
    if parts.hostname == "itunes.apple.com" and parts.path == "/search":
        return isinstance(result, dict) and isinstance(result.get("results"), list)
    if parts.hostname == "api.tvmaze.com":
        if parts.path == "/search/shows":
            return isinstance(result, list)
        return (isinstance(result, dict) and type(result.get("id")) is int
                and result["id"] > 0)
    if parts.hostname in ("www.wikidata.org", "commons.wikimedia.org") and isinstance(result, dict):
        action = parse_qs(parts.query).get("action", [None])[0]
        if action == "wbsearchentities":
            return isinstance(result.get("search"), list)
        if action == "wbgetentities":
            return isinstance(result.get("entities"), dict)
        if action == "query":
            if "query" in result:
                query = result["query"]
                return isinstance(query, dict) and isinstance(query.get("pages"), dict)
            return "batchcomplete" in result and "continue" not in result
    return False
