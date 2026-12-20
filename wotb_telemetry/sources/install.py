from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


def read_install_info(install_dir: Path | None) -> dict[str, Any]:
    if install_dir is None:
        return {"available": False, "path": None, "reason": "install_not_found"}
    info: dict[str, Any] = {
        "available": True,
        "path": str(install_dir),
        "game_info_path": str(install_dir / "game_info.xml"),
        "executable_path": str(install_dir / "tanksblitz.exe"),
        "app_id": None,
        "version_name": None,
        "client_version": None,
        "localization": None,
        "client_type": None,
    }
    try:
        tree = ET.parse(install_dir / "game_info.xml")
        game = tree.getroot().find("game")
        if game is not None:
            info["app_id"] = _text(game.find("id"))
            info["localization"] = _text(game.find("localization"))
            info["client_type"] = _text(game.find("client_type"))
            info["version_name"] = _text(game.find("version_name"))
            parts = game.find("part_versions")
            if parts is not None:
                for part in parts.findall("version"):
                    if part.get("name") == "client":
                        info["client_version"] = part.get("installed")
                        break
    except (OSError, ET.ParseError) as exc:
        info["available"] = False
        info["reason"] = f"game_info_parse_error: {exc}"
    return info


def _text(element: ET.Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    return element.text.strip() or None
