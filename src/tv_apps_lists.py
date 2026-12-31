"""TV app lists: playlists, which belong to one person, and collections, which everybody sees.

The library tree is one for the whole house and stays as it is. Here a copy with a person's own lists is
made beside it, so that every page finds lists like any item. Apps can look at lists and play them, not
change them.
"""
from __future__ import annotations

import copy
import json
import threading
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from tv_apps_library import ROOT_ID, Item, Snapshot, file_id, item_id, plain, sort_name

COLLECTIONS = item_id("CollectionFolder", "boxsets")
COVERS = 3                                      # entries tried for a picture
PEOPLE = 64                                     # copies kept for one library


@dataclass(frozen=True)
class HouseList:
    """A playlist or collection as this house keeps it."""
    id: str                                     # 32 lower-case hex digits, as every item id
    user_id: str                                # whose playlist; "" for a collection, which everybody sees
    kind: str                                   # Playlist | BoxSet
    name: str
    entries: tuple[str, ...]                    # Item.saved_as: a file's content key, or a series' id


_Rows = tuple[tuple[str, str, str, str, str], ...]
_kept: weakref.WeakKeyDictionary[Snapshot, dict[str | None, tuple[_Rows, Snapshot]]] = weakref.WeakKeyDictionary()
_kept_lock = threading.Lock()


# -- reading ---------------------------------------------------------------
def _rows(store: Any, uid: str | None) -> _Rows:
    with store.transaction(write=False) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'lists'").fetchone() is None:
            return ()                           # only an import makes the table
        return tuple(db.execute("SELECT id, user_id, kind, name, entries FROM lists WHERE user_id = '' OR user_id = ?"
                                " OR ? IS NULL ORDER BY id", (uid, uid)))


def _read(rows: _Rows) -> list[HouseList]:
    made = (HouseList(ident, owner, kind, name, tuple(json.loads(entries))) for ident, owner, kind, name, entries in rows)
    return sorted(made, key=lambda one: (one.kind, one.name.casefold(), one.id))


def saved(store: Any, uid: str) -> list[HouseList]:
    """This person's playlists and the house's collections, by name."""
    return _read(_rows(store, uid))


# -- laying them over the library ------------------------------------------
def lay(service: Any, uid: str | None) -> Snapshot:
    """The library as this person sees it. None stands for everybody's lists at once: only for finding a
    picture, which a stranger then gets for its secret tag alone."""
    base, rows = service.library.snapshot(), _rows(service.store, uid)
    if not rows:
        return base
    with _kept_lock:
        found = _kept.setdefault(base, {}).get(uid)
    if found is not None and found[0] == rows:
        return found[1]
    made = _laid(base, _read(rows))
    with _kept_lock:
        copies = _kept.setdefault(base, {})
        if len(copies) >= PEOPLE:
            copies.clear()
        copies[uid] = rows, made
    return made


def _laid(base: Snapshot, lists: Iterable[HouseList]) -> Snapshot:
    tree = copy.copy(base)
    tree.items, tree.children, tree.notes = dict(base.items), dict(base.children), {}
    views: dict[str, list[Item]] = {}
    for one in lists:
        found = [item for entry in one.entries if (item := base.items.get(entry) or base.items.get(file_id(entry)))]
        if not found:                           # nothing in it is here, or shared, at the moment
            continue
        # Everybody's playlists stand in a view of their own; collections have one view for all.
        view = COLLECTIONS if one.kind == "BoxSet" else item_id("UserView", f"playlists\0{one.user_id}")
        if one.kind == "BoxSet":                # by release, undated first: how the real server lists them
            found.sort(key=lambda i: (i.year or 0, i.sort, i.name, i.id))
        made = _item(base, one, view, found)
        tree.items[made.id], tree.children[made.id] = made, tuple(found)
        views.setdefault(view, []).append(made)
    for ident, inside in views.items():
        kind, name = ("CollectionFolder", "Collections") if ident == COLLECTIONS else ("UserView", "Playlists")
        tree.children[ident] = tuple(sorted(inside, key=lambda i: (i.sort, i.name, i.id)))
        tree.items[ident] = Item(ident, kind, name, parent=ROOT_ID, sort=name.lower(),
                                 added=max(i.added for i in inside), covers=tree.children[ident][0].covers)
    made_views = sorted((tree.items[ident] for ident in views), key=lambda i: i.sort)
    tree.children[ROOT_ID] = (*base.views, *made_views)
    new = [*made_views, *(item for inside in views.values() for item in inside)]
    tree.listed = tuple(sorted((*base.listed, *new), key=lambda i: (i.sort, i.name, i.id)))
    tree.plain = {**base.plain, **{item.id: plain(item.name) for item in new}}
    return tree


def _item(base: Snapshot, one: HouseList, view: str, found: list[Item]) -> Item:
    playlist = one.kind == "Playlist"
    files = [file for item in found for file in base.files(item)] if playlist else []
    return Item(one.id, one.kind, one.name, parent=view, view=view, sort=sort_name(one.name),
                added=max(item.added for item in found), year=None if playlist else found[0].year,
                ticks=sum(file.ticks for file in files),
                genres=tuple(dict.fromkeys(genre for item in found for genre in item.genres)),
                media="" if not playlist else "Audio" if all(f.kind == "Audio" for f in files) else "Video",
                covers=tuple(dict.fromkeys(item.album or item.id for item in found[:COVERS])))


def holding(tree: Snapshot, item: Item) -> list[Item]:
    """The collections an item is in, by name."""
    return [one for one in tree.children.get(COLLECTIONS, ())
            if any(entry.id == item.id for entry in tree.children[one.id])]


def reaching(tree: Snapshot, view: Item) -> list[Item]:
    """The collections with something from this library: what a film library's own collections page asks for."""
    return [one for one in tree.children.get(COLLECTIONS, ())
            if any(entry.view == view.id for entry in tree.children[one.id])]
