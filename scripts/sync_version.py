"""Synchronize the Electron manifest with the BoxAgent project version."""

import argparse
import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the manifests disagree")
    args = parser.parse_args()

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    panel_path = ROOT / "web/panel/package.json"
    panel = json.loads(panel_path.read_text(encoding="utf-8"))
    if panel["version"] == version:
        print(f"BoxAgent version {version}")
        return 0
    if args.check:
        parser.exit(
            1,
            f"Version mismatch (Python {version}, Electron {panel['version']}). "
            "Run make sync-version.\n",
        )
    panel["version"] = version
    panel_path.write_text(json.dumps(panel, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"BoxAgent version {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
