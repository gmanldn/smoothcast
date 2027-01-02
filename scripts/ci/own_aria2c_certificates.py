#!/usr/bin/env python3
"""Our own aria2c (docs/LINK_TOOLS.md) accepts a proper server certificate and refuses the others (#10789).

Fetches the program the app would fetch, and asks servers of our own on this computer. Needs openssl.
"""
from __future__ import annotations

import http.server
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import link_tools

# name -> (who signs, for which name, for what use, whether aria2c must accept it)
CASES = {
    "proper": ("ca", "localhost", "serverAuth", True),
    "other use": ("ca", "localhost", "clientAuth", False),
    "other name": ("ca", "example.test", "serverAuth", False),
    "unknown signer": ("stranger", "localhost", "serverAuth", False),
}


def openssl(*args: str, folder: Path) -> None:
    subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True, timeout=60)


def authority(name: str, folder: Path) -> None:
    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", f"/CN={name}", "-keyout",
            f"{name}.key", "-out", f"{name}.pem", folder=folder)


def certificate(number: int, signer: str, host: str, use: str, folder: Path) -> Path:
    (folder / "ext").write_text(f"basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage={use}\n"
                                f"subjectAltName=DNS:{host}\n", encoding="utf-8")
    openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={host}", "-keyout", "key", "-out", "csr", folder=folder)
    openssl("x509", "-req", "-in", "csr", "-CA", f"{signer}.pem", "-CAkey", f"{signer}.key", "-CAcreateserial", "-days", "2",
            "-extfile", "ext", "-out", "cert", folder=folder)
    both = folder / f"server{number}.pem"
    both.write_bytes((folder / "cert").read_bytes() + (folder / "key").read_bytes())
    return both


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_args) -> None:
        return


def accepted(program: str, both: Path, number: int, folder: Path) -> tuple[bool, str]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(both)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
        server.handle_error = lambda *_args: None  # a refused handshake is what some cases want
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        got = folder / f"got{number}"
        done = subprocess.run([program, "--no-conf=true", "--check-certificate=true", f"--ca-certificate={folder / 'ca.pem'}",
                               "--max-tries=1", "--disable-ipv6=true", f"--dir={folder}", f"--out={got.name}",
                               f"https://localhost:{server.server_port}/"], capture_output=True, text=True, timeout=60, check=False)
        server.shutdown()
    return done.returncode == 0 and got.is_file() and got.read_bytes() == b"ok", done.stdout[-600:]


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="sc-certificates-") as temp:
        folder = Path(temp)
        link_tools.root = lambda: folder / "link-tools"
        program = link_tools.fetch("aria2c")
        for name in ("ca", "stranger"):
            authority(name, folder)
        wrong = []
        for number, (case, (signer, host, use, wanted)) in enumerate(CASES.items()):
            answer, said = accepted(program, certificate(number, signer, host, use, folder), number, folder)
            print(json.dumps({"certificate": case, "accepted": answer, "expected": wanted}))
            if answer != wanted:
                wrong.append(case)
                print(said)
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
