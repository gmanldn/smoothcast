"""Certificate trust for the app's own HTTPS requests. No GTK.

A packaged app carries OpenSSL from the machine that built it, and that OpenSSL looks for
trusted certificates at the build machine's path. Where that path has none, the packaged list
is used instead. Verification is never relaxed, and SSL_CERT_FILE or SSL_CERT_DIR always wins.
"""
from __future__ import annotations

import os
from pathlib import Path
import socket
import ssl
import sys
import time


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


def _connects(context: ssl.SSLContext, host: str) -> bool:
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


def main(args: list[str]) -> int:
    """``--_smoothcast-https-check HOST``: one verified connection, for package checks only."""
    if len(args) != 1:
        return 2
    print(f"OpenSSL default: {'verified' if _connects(ssl.create_default_context(), args[0]) else 'REFUSED'}")
    works = _connects(default_context(), args[0])
    print(f"SmoothCast: {'verified' if works else 'REFUSED'}")
    return 0 if works else 1
