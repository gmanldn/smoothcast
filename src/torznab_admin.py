"""Local-account-only management of explicitly reviewed Torznab endpoints."""
import argparse
from getpass import getpass, GetPassWarning
import json
import sys
import warnings

from torznab_enrollment import Enrollment, Registry
from torznab_transport import LocalEndpoint


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Do not echo mistyped arguments: someone may have pasted a key.
        super().error("Invalid arguments. Use --help; enter keys only at the prompt.")


def _identity(endpoint):
    return endpoint.service, endpoint.indexer, endpoint.port


def _read_key():
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass("Local indexer API key (hidden): ")


def change(entries, action, target):
    matches = [entry for entry in entries if _identity(entry.endpoint) == _identity(target)]
    if action == "enrol":
        if matches:
            raise ValueError("Endpoint already enrolled. Use rotate to change its key.")
        return (*entries, Enrollment(target, True))
    if not matches:
        raise ValueError("Endpoint is not enrolled.")
    if action == "remove":
        return tuple(entry for entry in entries if entry not in matches)
    previous = matches[0]
    replacement = (Enrollment(target, previous.enabled) if action == "rotate" else
                   Enrollment(previous.endpoint, action == "enable"))
    return tuple(replacement if entry == previous else entry for entry in entries)


def main(argv=None, *, registry=None, read_key=None, out=None, err=None):
    parser = Parser(prog="smoothcast-torznab", description="Manage reviewed local indexers. Keys are prompted, never arguments.")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list", help="Show enrolled endpoints without credentials.")
    for action in ("enrol", "rotate", "enable", "disable", "remove", "test"):
        command = commands.add_parser(action, help="Ask an enrolled endpoint what it offers; changes nothing."
                                      if action == "test" else None)
        command.add_argument("service", choices=("jackett", "prowlarr", "torznab"))
        command.add_argument("indexer", help="Jackett slug, Prowlarr numeric ID, or for torznab the name before /api.")
        command.add_argument("port", type=int, help="Local loopback service port.")
    args = parser.parse_args(argv)
    registry = registry if registry is not None else Registry()
    read_key = read_key if read_key is not None else _read_key
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    try:
        if args.action == "test":
            import torznab_settings  # late: it imports this module
            result = torznab_settings.check({"action": "test", "service": args.service,
                                             "indexer": args.indexer, "port": args.port}, registry)
            detail = result.get("detail") or {}
            print(json.dumps({"ok": result["ok"], "state": result["state"], "message": result["message"],
                              "search_types": [mode["mode"] for mode in detail.get("modes", ())],
                              "categories": detail.get("category_count"),
                              "page_size": detail.get("limit_max")}, indent=2), file=out)
            return 0 if result["ok"] else 2
        if args.action != "list":
            # Validate the public identity before prompting for a secret.
            target = LocalEndpoint(args.service, args.indexer, args.port, "0" * 16)
            if args.action in ("enrol", "rotate"):
                target = LocalEndpoint(args.service, args.indexer, args.port, read_key())
            registry.edit(lambda current: change(current, args.action, target))
        print(json.dumps(registry.summary(), indent=2), file=out)
        return 0
    except (KeyboardInterrupt, EOFError, GetPassWarning):
        print("Cancelled; no credential was accepted.", file=err)
        return 130
    except (OSError, ValueError):
        # Never print exception details from a credential-bearing operation.
        print("Could not complete local indexer operation. Check the endpoint, action and private registry.", file=err)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
