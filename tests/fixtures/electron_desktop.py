"""Isolated real resource service; no Engine, microphone or model startup."""
import json
import os
import sys
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from boxagent.interfaces.desktop.pets import vrm
from boxagent.interfaces.desktop.pets.catalog import PetCatalog
from boxagent.interfaces.desktop.service import DesktopService

root = Path(__file__).resolve().parents[2]
data = Path(os.environ["BOXAGENT_DATA_DIR"])
soul = data / "SOUL.md"
soul.write_text("名字：伙伴\n\n测试角色。\n")
avatar = root / "assets/vrm/models/zome"
if os.environ.get("BOXAGENT_VRM_BASELINE_OUT"):
    # Keep the production bundle and native canvas; pin only the fixture's clock and randomness.
    source = vrm.WEB_ROOT
    fixture_assets = data / "visual-baseline-assets"
    fixture_assets.mkdir()
    for name in ("index.html", "motions"):
        (fixture_assets / name).symlink_to(source / name)
    clock = b"""(() => {
      let seed = 29;
      Math.random = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296);
      requestAnimationFrame = () => 0;
      window.visualBaselineFrozen = true;
    })();\n"""
    (fixture_assets / "viewer.js").write_bytes(clock + (source / "viewer.js").read_bytes())
    vrm.WEB_ROOT = fixture_assets
service = DesktopService(
    backend=Mock(),
    catalog=PetCatalog(data / "catalog", default_pet=avatar, bundled_root=avatar.parent),
    data_dir=data,
    log_dir=data / "logs",
    soul_file=soul,
    directory=avatar,
)
bad = service.catalog.root / "broken"
bad.mkdir(parents=True)
(bad / "pet.json").write_text(json.dumps({"type": "vrm", "version": 1, "model": "model.vrm"}))
(bad / "model.vrm").write_bytes(b"deliberately broken GLTF fixture")
try:
    for line in sys.stdin:
        request = json.loads(line)
        try:
            result = service.dispatch(request["method"], request.get("params", {}))
            response = {"id": request["id"], "ok": True, "result": result}
        except Exception as error:
            response = {"id": request["id"], "ok": False, "error": str(error)}
        print(json.dumps(response), flush=True)
finally:
    service.close()
    (data / "service-closed").touch()
