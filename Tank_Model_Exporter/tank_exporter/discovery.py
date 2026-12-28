"""Locate individual vehicle resources from an extracted folder or a full client Data tree."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import yaml

from .texture_io import decode_dvpl


@dataclass
class TankJob:
    name: str
    nation: str
    parameter_file: Path | None
    yaml_data: dict
    scene_file: Path
    collision_file: Path | None
    xml_file: Path | None


def _read_yaml(path: Path) -> dict:
    raw = decode_dvpl(path.read_bytes())
    data = yaml.safe_load(raw.decode('utf-8-sig')) or {}
    return data if isinstance(data, dict) else {}


def _find_existing(base: Path, relative: str | None, expected_suffix: str | None = None) -> Path | None:
    if not relative:
        return None
    clean = relative.replace('\\', '/').replace('~res:/', '').lstrip('/')
    target = base.joinpath(*[p for p in clean.split('/') if p and p != '.'])
    candidates = [target]
    if expected_suffix and not str(target).lower().endswith(expected_suffix.lower()):
        candidates.append(Path(str(target) + expected_suffix))
    candidates += [Path(str(p) + '.dvpl') for p in list(candidates)]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _parameter_files(tanks_root: Path):
    root = tanks_root / 'Parameters'
    if not root.is_dir():
        return []
    paths = []
    for path in root.rglob('*'):
        if not path.is_file():
            continue
        low = path.name.lower()
        if low.endswith(('.yaml', '.yaml.dvpl')):
            paths.append(path)
    return sorted(paths)


def _xml_for_parameter(data_root: Path, nation: str, stem: str) -> Path | None:
    vehicle_root = data_root / 'XML' / 'item_defs' / 'vehicles'
    if not vehicle_root.is_dir():
        return None
    nation_dirs = [p for p in vehicle_root.iterdir() if p.is_dir() and p.name.lower() == nation.lower()]
    roots = nation_dirs or [vehicle_root]
    for root in roots:
        for suffix in ('.xml', '.xml.dvpl'):
            candidate = root / f'{stem}{suffix}'
            if candidate.is_file():
                return candidate
    # Fall back to a case-insensitive recursive lookup for client packages with changed casing.
    candidates = []
    for root in roots:
        for path in root.rglob('*'):
            if path.is_file() and path.name.lower() in (f'{stem}.xml', f'{stem}.xml.dvpl'):
                candidates.append(path)
    return sorted(candidates)[0] if candidates else None


def normalize_tanks_root(path) -> tuple[Path, Path, Path]:
    """Return (Data/3d/Tanks, Data/3d, Data) from any of those directory levels."""
    root = Path(path).expanduser().resolve()
    if root.name.lower() == 'data':
        data_root = root
        model_root = data_root / '3d'
        tanks_root = model_root / 'Tanks'
    elif root.name.lower() == '3d':
        model_root = root
        data_root = root.parent
        tanks_root = root / 'Tanks'
    elif (root / 'Parameters').is_dir():
        tanks_root = root
        model_root = root.parent
        data_root = model_root.parent
    elif (root / '3d' / 'Tanks' / 'Parameters').is_dir():
        data_root = root
        model_root = root / '3d'
        tanks_root = model_root / 'Tanks'
    else:
        raise FileNotFoundError(
            f"Cannot find Parameters directory under {root}. Pass Data, Data/3d, or Data/3d/Tanks."
        )
    if not (tanks_root / 'Parameters').is_dir():
        raise FileNotFoundError(f"Tank parameters directory not found: {tanks_root / 'Parameters'}")
    return tanks_root, model_root, data_root


def discover_all_tanks(tanks_root) -> list[TankJob]:
    tanks_root, model_root, data_root = normalize_tanks_root(tanks_root)
    jobs = []
    seen_models = set()
    for parameter_file in _parameter_files(tanks_root):
        try:
            params = _read_yaml(parameter_file)
        except Exception as exc:
            print(f"[skip] Cannot parse {parameter_file}: {exc}")
            continue
        resources = params.get('resourcesPath') or {}
        model_ref = resources.get('blitzModelPath')
        if not isinstance(model_ref, str) or not model_ref:
            continue
        scene = _find_existing(model_root, model_ref, '.sc2')
        if scene is None:
            print(f"[skip] Model not found for {parameter_file}: {model_ref}")
            continue
        geometry = _find_existing(model_root, str(Path(model_ref.replace('\\', '/')).with_suffix('.scg')))
        if geometry is None:
            print(f"[skip] Geometry not found for {parameter_file}: {model_ref}")
            continue
        collision = _find_existing(model_root, resources.get('collisionMesh'), '.sc2')
        relative_model = Path(model_ref.replace('\\', '/'))
        stem = relative_model.stem
        nation = parameter_file.parent.name
        model_key = str(scene.resolve()).lower()
        # Parameter tables can contain aliases for the same visual model; export each source scene once.
        if model_key in seen_models:
            continue
        seen_models.add(model_key)
        xml = _xml_for_parameter(data_root, nation, stem)
        jobs.append(TankJob(name=stem, nation=nation, parameter_file=parameter_file,
                            yaml_data=params, scene_file=scene, collision_file=collision, xml_file=xml))
    return jobs


def find_metadata_for_scene(scene_path, tanks_root):
    scene_path = Path(scene_path).expanduser().resolve()
    tanks_root, model_root, data_root = normalize_tanks_root(tanks_root)
    target = str(scene_path).lower()
    for parameter_file in _parameter_files(tanks_root):
        try:
            params = _read_yaml(parameter_file)
        except Exception:
            continue
        model_ref = (params.get('resourcesPath') or {}).get('blitzModelPath')
        candidate = _find_existing(model_root, model_ref, '.sc2') if model_ref else None
        if candidate and str(candidate.resolve()).lower() == target:
            nation = parameter_file.parent.name
            stem = Path(model_ref.replace('\\', '/')).stem
            collision = _find_existing(model_root, (params.get('resourcesPath') or {}).get('collisionMesh'), '.sc2')
            xml = _xml_for_parameter(data_root, nation, stem)
            return TankJob(stem, nation, parameter_file, params, candidate, collision, xml)
    return None


def infer_local_collision(scene_path: Path, asset_root: Path) -> Path | None:
    """Best-effort pairing for small extracted archives (e.g. visual + nation collision scene)."""
    stem = scene_path.stem.removesuffix('.sc2')
    candidates = [p for p in list(asset_root.glob('*.sc2')) + list(asset_root.glob('*.sc2.dvpl'))
                  if p.resolve() != scene_path.resolve()]
    preferred = [p for p in candidates if stem.lower() in p.name.lower() and
                 any(token in p.name.lower() for token in ('collision', 'ussr-', 'china-', 'germany-', 'usa-'))]
    if len(preferred) == 1:
        return preferred[0]
    # The archive provided with the initial Object 140 sample uses the nation-prefixed name.
    preferred = [p for p in candidates if re.search(r'(?i)^(ussr|china|germany|usa|uk|france|japan|european|sweden|poland)-', p.name)
                 and stem.lower() in p.name.lower()]
    return preferred[0] if len(preferred) == 1 else None
