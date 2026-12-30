import xml.etree.ElementTree as ET

import numpy as np

from tank_exporter.armor import read_plates, split_by_plate


def test_plates_and_external_flag():
    node = ET.fromstring('<t><armor><armor_1>185</armor_1>'
                         '<armor_2>60<vehicleDamageFactor>0.0</vehicleDamageFactor></armor_2><gun>40</gun></armor></t>')
    assert read_plates(node) == {1: (185.0, False), 2: (60.0, True)}


def test_triangles_are_grouped_by_plate_number():
    ids = np.array([1, 1, 1, 2, 2, 2], dtype=np.float32)
    groups = dict(split_by_plate(ids, [0, 1, 2, 3, 4, 5]))
    assert groups[1].tolist() == [[0, 1, 2]] and groups[2].tolist() == [[3, 4, 5]]
