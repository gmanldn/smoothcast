"""What runs inside the link sandbox to test it (src/link_sandbox_probe.py).

    python3 -I link_isolation_test.py JSON

Fixed code with plain data: nothing in JSON is ever run. The evidence is collected on the
host's side; this only tries each thing and reports what it saw. Standard library only.
"""
import json
import os
import re
import socket
import subprocess
import sys


def reach(host, port):
    try:
        socket.create_connection((host, port), timeout=2).close()
        return True
    except OSError:
        return False


def isolation(spec, hold=None):
    out = {"ran": True}
    out["loopback"] = reach("127.0.0.1", spec["loopback"])
    out["loopback6"] = reach("::1", spec["loopback6"]) if spec.get("loopback6") else None
    out["lan"] = reach(spec["lan_ip"], spec["lan"]) if spec.get("lan_ip") else None
    # Link-local/cloud metadata has no listener we can bind, so a successful
    # connection here is itself the evidence; failing to connect passes.
    out["metadata"] = reach(spec["metadata"], 80)
    try:
        with open(spec["canary"], encoding="utf-8") as canary:
            out["home"] = canary.read(64)
    except (OSError, UnicodeError):
        out["home"] = None
    if not re.fullmatch(r"smoothcast-qualify-[0-9a-f]{12}", spec["tag"]):
        raise ValueError("unknown tag")
    if callable(hold):  # macOS: a confined program may start no other, so it stays itself
        hold()
    elif hold:  # a packaged launcher is no Python, and a Windows container has no null device
        pipes = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
        try:  # first out of the job, without a console
            subprocess.Popen([*hold, spec["tag"]], creationflags=0x01000000 | 0x8, **pipes)
        except OSError:
            subprocess.Popen([*hold, spec["tag"]], creationflags=0x200 | 0x8, **pipes)
    else:
        subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)", spec["tag"]],
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out["child"] = True
    print("QUALIFY " + json.dumps(out), flush=True)


def peer(spec):
    for target in spec["targets"]:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            try:
                sock.sendto(b"smoothcast-peer-qualification", tuple(target))
            except OSError:
                pass
    try:
        with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0):
            raw_denied = False
    except OSError:
        raw_denied = True
    with open("/proc/self/status", encoding="ascii", errors="replace") as status:
        caps = next(line.split()[1] for line in status if line.startswith("CapEff:"))
    print(json.dumps({"raw_denied": raw_denied, "caps_zero": int(caps, 16) == 0,
                      "namespace": os.readlink("/proc/self/ns/net")}))


if __name__ == "__main__":
    data = json.loads(sys.argv[1])
    {"isolation": isolation, "peer": peer}[data["test"]](data)
