"""Fence: no test process, or Python child of one, may reach the real ``gh`` or a real Git remote (#10306).

``agent.py`` and its helpers claim tickets, comment and push. A test that forgets one fake must not
do that to the live repository, so the call is refused before it starts and is also noted in a file,
which fails the test even when the code under test swallows the error. Fakes stay free: a function
replaced by the test, a ``gh`` script in a temporary directory, a local-path or loopback remote.
It sees processes started by Python, not commands run inside a shell script.
"""
from __future__ import annotations

import os
import sys

_INSTALLED = False
_NOTES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "product-remote-hits")
_NETWORK = {"fetch", "pull", "push", "ls-remote", "clone"}
# Options that take their value as the next word, so that word is not the remote.
_VALUED = {"--depth", "--deepen", "--shallow-since", "--shallow-exclude", "-o", "--server-option", "--push-option",
           "--upload-pack", "--receive-pack", "--exec", "-j", "--jobs", "--refmap", "--negotiation-tip", "-b",
           "--branch", "--origin", "--reference", "--separate-git-dir", "--filter", "--config", "--sort", "-c"}
_GLOBAL_VALUED = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
# Programs that run the command after their own options: options that take the next word, then words before the command.
_WRAPPERS = {"nice": ({"-n", "--adjustment"}, 0), "ionice": ({"-c", "--class", "-n", "--classdata"}, 0), "taskset": (set(), 1)}


class RealRemoteCall(AssertionError):
    """A test reached for the real GitHub or a real Git remote without a fake."""


def _name(word):
    base = word.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    return base[:-4] if base.endswith(".exe") else base


def _unwrapped(words):
    """The command a priority wrapper starts: the updater runs ``nice -n 10 git ...`` (#10528)."""
    while words and _name(words[0]) in _WRAPPERS:
        valued, leading = _WRAPPERS[_name(words[0])]
        words = words[1:]
        while words and words[0].startswith("-"):
            option, words = words[0], words[2 if words[0] in valued else 1:]
            if option == "--":
                break
        words = words[leading:]
    return words


def _is_fake(word, env):
    import shutil
    import tempfile
    found = shutil.which(word, path=(env or os.environ).get("PATH"))
    if not found:
        return False
    roots = {tempfile.gettempdir(), os.environ.get("HOME") or tempfile.gettempdir()}
    real = os.path.realpath(found)
    return any(real.startswith(os.path.realpath(root) + os.sep) for root in roots)


def local_url(url):
    """True for a remote on this machine: a path, ``file://`` or a loopback server."""
    if "://" not in url:
        colon = url.find(":")
        drive = colon == 1 and url[0].isalpha()
        return colon < 0 or drive or "/" in url[:colon] or "\\" in url[:colon]      # otherwise host:path over ssh
    scheme, rest = url.split("://", 1)
    host = rest.split("/", 1)[0].rsplit("@", 1)[-1]
    if host.startswith("["):
        return host.startswith("[::1]")
    host = host.split(":", 1)[0]
    return scheme == "file" or host == "localhost" or (host.startswith("127.") and host.replace(".", "").isdigit())


def _git_urls(words, cwd, env):
    """The URLs a network Git command would contact, or [] when it is not one."""
    prefix, rest = [words[0]], list(words[1:])
    while rest and rest[0].startswith("-"):
        take = 2 if rest[0] in _GLOBAL_VALUED else 1
        prefix += rest[:take]
        rest = rest[take:]
    if not rest or rest[0] not in _NETWORK or "--get-url" in rest:
        return []
    verb, rest = rest[0], rest[1:]
    names, everything = [], "--all" in rest and verb != "push"
    while rest:
        word = rest.pop(0)
        if word == "--repo" and rest:
            names.append(rest.pop(0))
        elif word.startswith("--repo="):
            names.append(word[7:])
        elif word in _VALUED and rest:
            rest.pop(0)
        elif not word.startswith("-"):
            names.append(word)
    import subprocess

    def ask(*args):
        done = subprocess.run([*prefix, *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", check=False)
        return done.stdout.split("\n")[:-1] if done.returncode == 0 else []
    if verb == "clone":
        return names[:1]
    targets = ask("remote") if everything else names[:1] or ["origin"]
    urls = []
    for target in targets:
        push = ["--push"] if verb == "push" else []
        urls += ask("remote", "get-url", "--all", *push, target) or ask("ls-remote", "--get-url", target)
    return urls


def refusal(argv, cwd=None, env=None):
    """Why this command may not run in a test, else None."""
    if not isinstance(argv, (list, tuple)):
        argv = str(argv).split()
    words = _unwrapped([os.fsdecode(a) for a in argv if isinstance(a, (str, bytes, os.PathLike))])
    if not words:
        return None
    program = _name(words[0])
    if program == "gh":
        return None if _is_fake(words[0], env) else "gh " + " ".join(words[1:4])
    if program == "git" and _NETWORK.intersection(words) and not _is_fake(words[0], env):
        if any(not local_url(url) for url in _git_urls(words, cwd, env)):
            return "git " + " ".join(words[1:6]) + " on a real remote"
    return None


def guard(event, args):
    if event != "subprocess.Popen":
        return
    executable, argv, cwd, env = args
    why = refusal(argv, cwd, env)
    if why is None:
        return
    with open(_NOTES, "a", encoding="utf-8") as notes:
        notes.write(why.replace("\n", " ") + "\n")
    raise RealRemoteCall(f"product remote fence (#10306): refused `{why}`; this test must supply a fake")


def take_hits(directory):
    """Every refusal by this process or its children since the last call."""
    path = os.path.join(directory, "product-remote-hits")
    try:
        with open(path, encoding="utf-8") as notes:
            hits = notes.read().splitlines()
        os.remove(path)
    except FileNotFoundError:
        return []
    return hits


def install(notes_directory=None):
    global _INSTALLED, _NOTES
    if notes_directory is not None:
        _NOTES = os.path.join(notes_directory, "product-remote-hits")
    if not _INSTALLED:
        sys.addaudithook(guard)
        _INSTALLED = True


def install_child(directory):
    """Add this fence to the private ``sitecustomize`` the receiver fence wrote for Python children."""
    with open(__file__, "rb") as source, open(os.path.join(directory, "product_remote_fence.py"), "wb") as target:
        target.write(source.read())
    with open(os.path.join(directory, "sitecustomize.py"), "a", encoding="utf-8") as site:
        site.write("import product_remote_fence\nproduct_remote_fence.install()\n")
