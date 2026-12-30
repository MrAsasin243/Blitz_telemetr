"""Armor model: every plate of the collision mesh is coloured by its thickness.

The collision SCG stores a plate number per vertex (hard_joint); number N is armor_N in item_defs.
External modules (tracks, wheels, gun barrel, screens with vehicleDamageFactor 0) are grey.
"""
import numpy as np

GREY = (0.45, 0.45, 0.47, 1.0)
# thickness in mm -> colour, linear in between
SCALE = [(0, (0.20, 0.55, 0.95)), (30, (0.20, 0.75, 0.35)), (60, (0.95, 0.90, 0.20)),
         (100, (0.98, 0.55, 0.10)), (160, (0.90, 0.15, 0.10)), (260, (0.55, 0.05, 0.45))]


def colour(mm):
    xs = [s[0] for s in SCALE]
    return tuple(float(np.interp(mm, xs, [s[1][i] for s in SCALE])) for i in range(3)) + (1.0,)


def read_plates(node):
    """{plate number: (thickness, is_external)} from the <armor> block of a hull/turret/gun."""
    plates = {}
    armor = node.find('armor') if node is not None else None
    for child in armor if armor is not None else []:
        if not child.tag.startswith('armor_'):
            continue
        try:
            thickness = float((child.text or '').split()[0])
        except (IndexError, ValueError):
            continue
        factor = (child.findtext('vehicleDamageFactor') or '').strip()
        plates[int(child.tag[6:])] = (thickness, factor != '' and float(factor) == 0.0)
    return plates


def split_by_plate(ids, indices):
    """Yield (plate number, triangle indices). A triangle belongs to the plate of its first vertex."""
    tris = np.asarray(indices).reshape(-1, 3)
    plate = np.asarray(ids).reshape(len(ids), -1)[:, 0].astype(int)[tris[:, 0]]
    for number in np.unique(plate):
        yield int(number), tris[plate == number]
