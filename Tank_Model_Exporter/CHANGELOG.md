# Changelog

## 1.0.0

- Выделен отдельный пакет `tank_exporter`, не требующий `blitz_map_tool`.
- Добавлен режим экспорта одного танка по папке или точному `.sc2` пути.
- Добавлен поиск всех танков по `Data/3d/Tanks/Parameters` через `resourcesPath.blitzModelPath`.
- Добавлена автоматическая привязка XML, YAML, collision-сцены и общих текстур.
- Добавлен batch-отчёт `export_report.json` и manifest на каждую модель.
- Добавлена проверка ссылок GLB и создание Blender-совместимой копии.
- Сохранено исходное UV-развёртывание из SCG без применения YAML `textureTransform.scale` к базовым текстурам.
\n\n## Unreleased

- Turret/gun pivots are estimated from geometry when no XML is given; `hullPosition` is added when it is.
- Fixed gun pitch direction: in item_defs a negative `pitchLimits` value means barrel up.
- Destroyed tracks and the far-LOD wheel copy are no longer exported over the intact chassis.
- Armor GLB: one mesh per plate (`hard_joint` = `armor_N`), coloured by thickness, named with millimetres; external modules (tracks, wheels, barrel, screens) are grey.
- Output metadata stores source file names only.
- Removed support for packed client files: all inputs must be unpacked beforehand.
- New `<tank>_stats.json`: hit points, speed, turret, gun, shells, chassis, engine, armor.

