"""The Python entrypoint launches one installed Electron desktop host."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from boxagent.bootstrap.electron_launch import run_electron
from boxagent.bootstrap.settings import load_settings


@pytest.mark.parametrize("platform", ["darwin", "win32"])
@pytest.mark.parametrize("dev", [False, True])
@pytest.mark.parametrize("codex_available", [False, True])
def test_launch_passes_runtime_and_arguments_without_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, dev: bool,
    codex_available: bool,
) -> None:
    monkeypatch.setattr("boxagent.bootstrap.electron_launch.sys.platform", platform)
    panel = tmp_path / "web/panel"
    executable = (
        panel
        / "node_modules/electron/dist"
        / (
            "electron.exe"
            if __import__("sys").platform == "win32"
            else "Electron.app/Contents/MacOS/Electron"
        )
    )
    executable.parent.mkdir(parents=True)
    executable.touch()
    dev_url = "http://127.0.0.1:5173/"
    if dev:
        monkeypatch.setenv("VITE_DEV_SERVER_URL", dev_url)
    else:
        monkeypatch.delenv("VITE_DEV_SERVER_URL", raising=False)
        (panel / "dist").mkdir()
        for name in ("index", "pet", "companion"):
            (panel / f"dist/{name}.html").write_text("fixture")
    settings = replace(load_settings(), root=tmp_path, data_dir=tmp_path / "data")
    codex = tmp_path / "runtime with spaces" / "codex"
    def detect(root: Path) -> Path:
        assert root == tmp_path
        if not codex_available:
            raise RuntimeError("runtime unavailable")
        return codex

    monkeypatch.delenv("BOXAGENT_CODEX_BIN", raising=False)
    monkeypatch.setattr("boxagent.bootstrap.electron_launch.resolve_codex_runtime", detect)
    from subprocess import CompletedProcess
    monkeypatch.setattr("boxagent.bootstrap.electron_launch.subprocess.run",
                        lambda *args, **kwargs: CompletedProcess(args, 0, str(executable)))
    from unittest.mock import Mock
    child = Mock()
    child.wait.return_value = 0
    launch = Mock(return_value=child)
    monkeypatch.setattr("boxagent.bootstrap.electron_launch.subprocess.Popen", launch)
    mac_launch = Mock(return_value=0)
    monkeypatch.setattr("boxagent.bootstrap.electron_launch._launch_macos", mac_launch)
    assert run_electron(settings, ["--pet", "a path with spaces"]) == 0
    if platform == "darwin":
        launch.assert_not_called()
        assert mac_launch.call_args.args[:2] == (executable, panel)
        env = mac_launch.call_args.args[2]
    else:
        mac_launch.assert_not_called()
        assert launch.call_args.args[0] == [str(executable), str(panel), "--desktop"]
        env = launch.call_args.kwargs["env"]
    assert json.loads(env["BOXAGENT_DESKTOP_ARGS"]) == ["--pet", "a path with spaces"]
    assert env["BOXAGENT_DATA_DIR"] == str(settings.data_dir)
    assert env.get("BOXAGENT_CODEX_BIN") == (str(codex) if codex_available else None)
    assert env.get("VITE_DEV_SERVER_URL") == (dev_url if dev else None)

    provided = tmp_path / "custom runtime" / "codex"
    monkeypatch.setenv("BOXAGENT_CODEX_BIN", str(provided))
    assert run_electron(settings, []) == 0
    if platform == "darwin":
        assert mac_launch.call_args.args[2]["BOXAGENT_CODEX_BIN"] == str(provided)
    else:
        assert launch.call_args.kwargs["env"]["BOXAGENT_CODEX_BIN"] == str(provided)



def test_missing_build_reports_installation(tmp_path: Path):
    settings = replace(load_settings(), root=tmp_path)
    with pytest.raises(RuntimeError, match="安装并构建"):
        run_electron(settings, [])


def test_start_uses_built_pages_and_dev_starts_vite() -> None:
    scripts = json.loads(
        (Path(__file__).resolve().parents[1] / "web/panel/package.json").read_text()
    )["scripts"]
    assert scripts["start"] == "node scripts/launch.cjs"
    assert scripts["dev"] == "node scripts/dev.mjs"
