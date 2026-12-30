"""Tank characteristics from item_defs: the vehicle XML overrides the shared definitions in components/."""
import xml.etree.ElementTree as ET
from pathlib import Path


def _find_shared(root, name):
    """A component is defined either at top level or inside <shared>."""
    if root is None:
        return None
    node = root.find(f'./shared/{name}')
    return node if node is not None else root.find(f'./{name}')


def _merge(base, over):
    """dict view of an element: values from `over` win over the shared `base`, recursively."""
    def view(elem):
        if len(elem) == 0:
            return (elem.text or '').strip()
        data = {child.tag: view(child) for child in elem}
        text = (elem.text or '').strip()
        if text and text != 'shared':
            data['value'] = text
        return data

    def combine(old, new):
        if isinstance(old, dict) and isinstance(new, dict):
            return {**old, **{k: combine(old.get(k), v) for k, v in new.items()}}
        if new in ('', 'shared', None) and old is not None:
            return old
        if isinstance(old, dict) and not isinstance(new, dict):
            return old
        return new

    result = {}
    for elem in (base, over):
        if elem is None:
            continue
        data = view(elem)
        if isinstance(data, dict):
            result = combine(result, data)
    return result


def _number(value):
    if isinstance(value, dict):
        return {k: _number(v) for k, v in value.items()}
    parts = value.split()
    try:
        numbers = [float(p) for p in parts]
    except ValueError:
        return value
    return numbers[0] if len(numbers) == 1 else numbers or value


def extract_stats(xml_path, turret_name=None, gun_name=None):
    """turret_name/gun_name are XML tags; by default the last (top) one is taken."""
    xml_path = Path(xml_path)
    root = ET.parse(xml_path).getroot()
    library = {}
    for kind in ('guns', 'shells', 'turrets', 'engines', 'chassis', 'radios'):
        path = xml_path.parent / 'components' / f'{kind}.xml'
        library[kind] = ET.parse(path).getroot() if path.is_file() else None

    def pick(path, wanted=None):
        items = list(root.find(path)) if root.find(path) is not None else []
        if not items:
            return None
        return next((i for i in items if i.tag == wanted), items[-1])

    def part(element, kind):
        if element is None:
            return {}
        return {'id': element.tag, **_number(_merge(_find_shared(library[kind], element.tag), element))}

    turret = pick('turrets0', turret_name)
    guns = list(turret.find('guns')) if turret is not None and turret.find('guns') is not None else []
    gun = next((g for g in guns if g.tag == gun_name), guns[-1] if guns else None)
    gun_stats = part(gun, 'guns')
    shells = []
    for tag, shot in (gun_stats.pop('shots', {}) or {}).items():
        shell = _find_shared(library['shells'], tag)
        info = _number(_merge(None, shell)) if shell is not None else {}
        extra = shot if isinstance(shot, dict) else {}
        for key in ('userString', 'description', 'price', 'icon', 'effects', 'blitz', 'isTracer', 'id'):
            info.pop(key, None)
        shells.append({'id': tag, **info, **extra})

    def clean(d, keys):
        return {k: d[k] for k in keys if k in d}

    turret_stats = part(turret, 'turrets')
    chassis = part(pick('chassis'), 'chassis')
    hull = _number(_merge(None, root.find('hull')))
    hp = (hull.get('maxHealth') or 0) + (turret_stats.get('maxHealth') or 0)
    pitch = gun_stats.get('pitchLimits')
    return {
        'vehicle': xml_path.stem,
        'hitPoints': hp,
        'speedKmh': _number(_merge(None, root.find('speedLimits'))),
        'viewRange': turret_stats.get('circularVisionRadius'),
        # in the XML a negative pitch means "barrel up"
        'gunElevationDeg': {'up': -pitch[0], 'down': pitch[1]} if isinstance(pitch, list) else None,
        'turret': clean(turret_stats, ('id', 'rotationSpeed', 'maxHealth', 'weight', 'armor', 'primaryArmor')),
        'gun': clean(gun_stats, ('id', 'reloadTime', 'aimingTime', 'shotDispersionRadius', 'shotDispersionFactors',
                                 'rotationSpeed', 'maxAmmo', 'clip', 'extraPitchLimits', 'turretYawLimits')),
        'shells': shells,
        'chassis': clean(chassis, ('id', 'rotationSpeed', 'terrainResistance', 'maxClimbAngle', 'weight', 'maxLoad')),
        'engine': clean(part(pick('engines'), 'engines'), ('id', 'power', 'weight', 'fireStartingChance')),
        'hull': clean(hull, ('maxHealth', 'weight', 'armor', 'primaryArmor')),
    }
