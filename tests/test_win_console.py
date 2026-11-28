import subprocess

import win_console


def test_should_install_only_on_windows_without_console():
    assert win_console.should_install("win32", None)
    assert not win_console.should_install("win32", object())
    assert not win_console.should_install("linux", None)


def test_install_ors_flag_and_is_idempotent(monkeypatch):
    seen = {}

    def fake_init(self, *args, **kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", fake_init)
    monkeypatch.delattr(subprocess.Popen, "_smoothcast_no_window", raising=False)
    assert win_console.install(force=True)
    assert win_console.install(force=True)
    subprocess.Popen(["x"], creationflags=0x4000)
    assert seen["creationflags"] == 0x4000 | win_console.CREATE_NO_WINDOW
    subprocess.Popen(["x"])
    assert seen["creationflags"] == win_console.CREATE_NO_WINDOW
    monkeypatch.delattr(subprocess.Popen, "_smoothcast_no_window", raising=False)


def test_not_installed_on_linux_with_console(monkeypatch):
    monkeypatch.delattr(subprocess.Popen, "_smoothcast_no_window", raising=False)
    assert not win_console.install()
