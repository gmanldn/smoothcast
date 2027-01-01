#!/usr/bin/env python3
"""Do the certificates inside a package verify a real website? For package checks only (#10497).

    packaged_trust.py PACKAGE/certifi/cacert.pem www.wikidata.org

The app itself reports offline, with ``--_smoothcast-trust-check``, that it uses this list.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import socket
import ssl
import time


def connects(context: ssl.SSLContext, host: str) -> bool:
    """True when verified, False when the certificate is refused. Retries network faults only."""
    for attempt in range(3):
        try:
            with socket.create_connection((host, 443), timeout=20) as raw, \
                    context.wrap_socket(raw, server_hostname=host):
                return True
        except ssl.SSLCertVerificationError:
            return False
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("certificates", type=Path)
    parser.add_argument("host")
    args = parser.parse_args()
    works = connects(ssl.create_default_context(cafile=str(args.certificates)), args.host)
    print(f"{args.host} with the packaged certificates: {'verified' if works else 'REFUSED'}")
    return 0 if works else 1


if __name__ == "__main__":
    raise SystemExit(main())
