"""Certificate trust for the app's own HTTPS requests. No GTK.

A packaged app carries OpenSSL from the machine that built it, and that OpenSSL looks for
trusted certificates at the build machine's path. Where that path has none, the packaged list
is used instead. Verification is never relaxed, and SSL_CERT_FILE or SSL_CERT_DIR always wins.
"""
from __future__ import annotations

import os
from pathlib import Path
import ssl
import sys


def _system_list_missing() -> bool:
    if sys.platform == "win32" or not getattr(sys, "frozen", False):
        return False  # Windows has its own certificate store; a source install uses the system's OpenSSL
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return False
    found = ssl.get_default_verify_paths()
    try:
        return not found.cafile and not (found.capath and any(Path(found.capath).iterdir()))
    except OSError:
        return True


def default_context() -> ssl.SSLContext:
    """``ssl.create_default_context`` that also works away from the machine that built the app."""
    context = ssl.create_default_context()
    if _system_list_missing():
        import certifi
        context.load_verify_locations(certifi.where())
    return context


def main() -> int:
    """``--_smoothcast-trust-check``: does this package bring certificates where the system has none?

    For package checks. It reads certificate lists only and opens no connection.
    """
    if not _system_list_missing():
        print("This system has its own certificates; the check would prove nothing here.")
        return 2
    before = ssl.create_default_context().cert_store_stats()["x509_ca"]
    context = default_context()
    trusted = context.cert_store_stats()["x509_ca"]
    strict = context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    print(f"trusted authorities: {before} from OpenSSL alone, {trusted} in SmoothCast; "
          f"certificates are {'always' if strict else 'NOT'} checked")
    return 0 if strict and before == 0 and trusted > 50 else 1
