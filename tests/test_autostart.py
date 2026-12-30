"""The login-autostart files for each platform, and the .env loader."""
import importlib.util
import os
import plistlib
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent


@pytest.fixture
def auto(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("autostart", ROOT / "scripts/autostart.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    repo = tmp_path / "My Repos" / "taskmaster"  # a space, as in many Windows/macOS paths
    monkeypatch.setattr(mod, "REPO", repo)
    monkeypatch.setattr(mod, "LOG", repo / "data/logs/taskmaster.log")
    monkeypatch.setattr(mod, "PIDFILE", repo / "data/taskmaster.pid")
    return mod, repo


def test_mac_plist(auto):
    mod, repo = auto
    plist = plistlib.loads(plistlib.dumps(mod.mac_plist("/opt/homebrew/bin/uv", 8123)))
    assert plist["ProgramArguments"][:2] == ["/opt/homebrew/bin/uv", "run"]
    assert plist["ProgramArguments"][-4:] == ["--host", "127.0.0.1", "--port", "8123"]
    assert plist["WorkingDirectory"] == str(repo) and plist["RunAtLoad"]
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    assert plist["EnvironmentVariables"]["PATH"].startswith("/opt/homebrew/bin:")


def test_systemd_unit(auto):
    mod, repo = auto
    unit = mod.systemd_unit("/home/u/.local/bin/uv", 8000)
    assert f"WorkingDirectory={repo}" in unit and "Restart=on-failure" in unit
    assert "ExecStart=/home/u/.local/bin/uv run --no-dev --frozen uvicorn taskmaster.app:app --host 127.0.0.1 --port 8000" in unit
    assert "WantedBy=default.target" in unit


def test_windows_launcher_quotes_paths_with_spaces(auto):
    mod, repo = auto
    uv = r"C:\Users\A B\.local\bin\uv.exe"
    line = mod.windows_cmdline(uv, 8000)
    # Outer quotes around the whole line, inner quotes around each path.
    assert line.startswith('cmd /c ""C:\\Users\\A B\\.local\\bin\\uv.exe" run ')
    assert line.endswith(f'>> "{repo / "data/logs/taskmaster.log"}" 2>&1"')
    vbs = mod.windows_vbs(uv, 8000)
    assert 'shell.Run "cmd /c """"C:\\Users\\A B' in vbs  # quotes doubled inside the VBScript literal
    assert "TASKMASTER_PIDFILE" in vbs and "Loop" in vbs and ", 0, True" in vbs


def test_port_from_env_file(auto, monkeypatch):
    mod, repo = auto
    monkeypatch.delenv("TASKMASTER_PORT", raising=False)
    repo.mkdir(parents=True)
    (repo / ".env").write_text("# settings\nexport TASKMASTER_PORT='8456'\n")
    assert mod.port() == 8456


def test_env_file_loader(tmp_path, monkeypatch):
    from taskmaster import load_env_file
    f = tmp_path / ".env"
    f.write_text('# c\nTM_A=1\nexport TM_B="two words"\nTM_C=keep\n\nnot a line\n')
    monkeypatch.setenv("TM_C", "already set")
    for k in ("TM_A", "TM_B"):
        monkeypatch.delenv(k, raising=False)
    assert sorted(load_env_file(str(f))) == ["TM_A", "TM_B"]
    assert (os.environ["TM_A"], os.environ["TM_B"], os.environ["TM_C"]) == ("1", "two words", "already set")
    assert load_env_file(str(tmp_path / "missing")) == [] and load_env_file("") == []
