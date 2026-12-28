#!/usr/bin/env python3
"""Pure base-to-head OpenAPI compatibility diff (#8240).

Compares two OpenAPI documents (base = what installed consumers know, head =
the candidate) and returns findings. ``breaking`` findings mean an old
consumer or old producer can fail; ``additive`` ones are safe to ignore.
No I/O except the optional CLI, which compares two JSON files.
"""
from __future__ import annotations

import datetime
import json
import sys
from typing import Any

METHODS = ("get", "put", "post", "delete", "patch", "head", "options")


def _resolve(doc: dict, node: Any, depth: int = 0) -> Any:
    while isinstance(node, dict) and "$ref" in node and depth < 16:
        target: Any = doc
        for part in str(node["$ref"]).lstrip("#/").split("/"):
            target = target.get(part, {}) if isinstance(target, dict) else {}
        node, depth = target, depth + 1
    return node if isinstance(node, dict) else {}


def _types(schema: dict) -> set:
    kind = schema.get("type")
    return set(kind) if isinstance(kind, list) else ({kind} if kind else set())


def _schema(base_doc, head_doc, base, head, where, direction, out, depth=0):
    """direction 'request': head must accept all base requests; 'response': head must keep what base promised."""
    base, head = _resolve(base_doc, base), _resolve(head_doc, head)
    if depth > 8 or not base or not head:
        return
    bt, ht = _types(base), _types(head)
    if bt and ht and (bt - ht if direction == "response" else ht - bt):
        out.append(("breaking", "type-changed", where))
    be, he = base.get("enum"), head.get("enum")
    if be is not None and he is not None:
        if direction == "request" and set(map(str, be)) - set(map(str, he)):
            out.append(("breaking", "enum-narrowed", where))
        if direction == "response" and set(map(str, he)) - set(map(str, be)):
            out.append(("breaking", "enum-widened", where))
    bp, hp = base.get("properties", {}), head.get("properties", {})
    breq, hreq = set(base.get("required", [])), set(head.get("required", []))
    for name in sorted(set(bp) | set(hp)):
        here = f"{where}.{name}"
        if name in bp and name not in hp:
            out.append(("breaking", "field-removed", here))
        elif name in hp and name not in bp:
            if direction == "request" and name in hreq:
                out.append(("breaking", "required-field-added", here))
            else:
                out.append(("additive", "field-added", here))
        else:
            _schema(base_doc, head_doc, bp[name], hp[name], here, direction, out, depth + 1)
    if direction == "request" and hreq - breq - (set(hp) - set(bp)):
        for name in sorted(hreq - breq - (set(hp) - set(bp))):
            out.append(("breaking", "field-now-required", f"{where}.{name}"))
    if direction == "response" and breq - hreq:
        for name in sorted(breq - hreq):
            out.append(("breaking", "guaranteed-field-now-optional", f"{where}.{name}"))


def _body(doc, op):
    content = _resolve(doc, op.get("requestBody", {})).get("content", {})
    return {k: v.get("schema") for k, v in content.items() if isinstance(v, dict) and v.get("schema")}


def _responses(doc, op):
    result = {}
    for code, resp in op.get("responses", {}).items():
        for mime, body in _resolve(doc, resp).get("content", {}).items():
            if isinstance(body, dict) and body.get("schema"):
                result[f"{code} {mime}"] = body["schema"]
    return result


def _params(doc, path_item, op):
    """Map (in, name) -> (required, schema) for path-level and operation-level parameters."""
    result = {}
    for item in list(path_item.get("parameters", [])) + list(op.get("parameters", [])):
        item = _resolve(doc, item)
        if isinstance(item, dict) and item.get("name"):
            result[(item.get("in", "query"), item["name"])] = (bool(item.get("required")), item.get("schema") or {})
    return result


def compare(base: dict, head: dict) -> list[tuple[str, str, str]]:
    """Return sorted (severity, kind, location) findings; empty base is refused."""
    if not isinstance(base, dict) or not base.get("paths"):
        raise ValueError("absent or empty base document cannot certify compatibility")
    if not isinstance(head, dict) or "paths" not in head:
        raise ValueError("head document has no paths")
    out: list[tuple[str, str, str]] = []
    bpaths, hpaths = base["paths"], head["paths"]
    for path in sorted(set(bpaths) | set(hpaths)):
        if path not in hpaths:
            out.append(("breaking", "path-removed", path))
            continue
        if path not in bpaths:
            out.append(("additive", "path-added", path))
            continue
        for method in METHODS:
            bop, hop = bpaths[path].get(method), hpaths[path].get(method)
            where = f"{method.upper()} {path}"
            if bop and not hop:
                out.append(("breaking", "method-removed", where))
            elif hop and not bop:
                out.append(("additive", "method-added", where))
            elif bop and hop:
                if bop.get("security") != hop.get("security"):
                    # Any auth change is reviewed; dropping a requirement is a silent access downgrade.
                    out.append(("breaking", "security-changed", where))
                bp_, hp_ = _params(base, bpaths[path], bop), _params(head, hpaths[path], hop)
                for key in sorted(set(bp_) | set(hp_)):
                    label = f"{where} {key[0]}:{key[1]}"
                    if key not in hp_:
                        out.append(("breaking", "parameter-removed", label))
                    elif key not in bp_:
                        kind = "required-parameter-added" if hp_[key][0] else "parameter-added"
                        out.append(("breaking" if hp_[key][0] else "additive", kind, label))
                    else:
                        if hp_[key][0] and not bp_[key][0]:
                            out.append(("breaking", "parameter-now-required", label))
                        _schema(base, head, bp_[key][1], hp_[key][1], label, "request", out)
                bb, hb = _body(base, bop), _body(head, hop)
                for mime in sorted(bb):
                    if mime not in hb:
                        out.append(("breaking", "request-media-removed", f"{where} {mime}"))
                    else:
                        _schema(base, head, bb[mime], hb[mime], f"{where} request", "request", out)
                br, hr = _responses(base, bop), _responses(head, hop)
                for key in sorted(br):
                    if key in hr:
                        _schema(base, head, br[key], hr[key], f"{where} {key}", "response", out)
                for code in sorted(set(bop.get("responses", {})) - set(hop.get("responses", {}))):
                    out.append(("breaking", "response-removed", f"{where} {code}"))
    return sorted(set(out))


def breaking(findings) -> list[tuple[str, str, str]]:
    return [f for f in findings if f[0] == "breaking"]


SPEC = "docs/api/openapi.json"
WAIVERS = "docs/api/compat-waivers.json"


def load_waivers(text: str | None, today: datetime.date | None = None) -> set[tuple[str, str]]:
    """Parse reviewed waivers: [{kind, location, reason, ticket, expires}].

    Incomplete entries and malformed ``expires`` (ISO date) are refused. A waiver
    excuses a breaking change only through its expiry day; afterwards it is
    ignored, so the change blocks again until it is renewed or properly negotiated.
    """
    if not text:
        return set()
    entries = json.loads(text)
    if not isinstance(entries, list):
        raise ValueError("waivers must be a JSON list")
    today = today or datetime.date.today()
    out = set()
    for entry in entries:
        if not isinstance(entry, dict) or not all(
            str(entry.get(k, "")).strip() for k in ("kind", "location", "reason", "ticket", "expires")
        ):
            raise ValueError("each waiver needs kind, location, reason, ticket and expires")
        try:
            expires = datetime.date.fromisoformat(str(entry["expires"]))
        except ValueError as exc:
            raise ValueError("waiver expires must be an ISO date (YYYY-MM-DD)") from exc
        if expires >= today:
            out.add((entry["kind"], entry["location"]))
    return out


def unwaived(found, waivers) -> list[tuple[str, str, str]]:
    return [f for f in breaking(found) if (f[1], f[2]) not in waivers]


def _git_show(repo: str, ref: str, path: str) -> str | None:
    import subprocess

    done = subprocess.run(
        ["git", "-C", repo, "show", f"{ref}:{path}"], capture_output=True, text=True, check=False
    )
    return done.stdout if done.returncode == 0 else None


def run_ref(base_ref: str, head_ref: str | None, repo: str = ".") -> int:
    """Compare SPEC at base_ref with head_ref (default: working tree); waivers come from the head."""
    base_text = _git_show(repo, base_ref, SPEC)
    if head_ref:
        head_text, waiver_text = _git_show(repo, head_ref, SPEC), _git_show(repo, head_ref, WAIVERS)
    else:
        def read(name):
            try:
                with open(f"{repo}/{name}", encoding="utf-8") as handle:
                    return handle.read()
            except OSError:
                return None
        head_text, waiver_text = read(SPEC), read(WAIVERS)
    try:
        if base_text is None or head_text is None:
            raise ValueError(f"{SPEC} missing at base or head")
        found = compare(json.loads(base_text), json.loads(head_text))
        waivers = load_waivers(waiver_text)
    except ValueError as exc:  # json errors are ValueError too
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    for severity, kind, where in found:
        mark = " (waived)" if severity == "breaking" and (kind, where) in waivers else ""
        print(f"{severity}\t{kind}\t{where}{mark}")
    return 1 if unwaived(found, waivers) else 0


def main(argv: list[str]) -> int:
    args = argv[1:]
    if args and args[0] == "--base":
        head = None
        if len(args) == 4 and args[2] == "--head":
            head = None if args[3] == "working-tree" else args[3]
        elif len(args) != 2:
            print("usage: api_compat.py --base REF [--head REF|working-tree]", file=sys.stderr)
            return 2
        return run_ref(args[1], head)
    if len(argv) != 3:
        print("usage: api_compat.py BASE.json HEAD.json", file=sys.stderr)
        return 2
    docs = []
    for name in argv[1:]:
        with open(name, encoding="utf-8") as handle:
            docs.append(json.load(handle))
    try:
        found = compare(*docs)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    for severity, kind, where in found:
        print(f"{severity}\t{kind}\t{where}")
    return 1 if breaking(found) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
