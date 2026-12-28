# Changelog

## 1.0.0

- Выделен отдельный пакет `tank_exporter`, не требующий `blitz_map_tool`.
- Добавлен режим экспорта одного танка по папке или точному `.sc2` пути.
- Добавлен поиск всех танков по `Data/3d/Tanks/Parameters` через `resourcesPath.blitzModelPath`.
- Добавлена автоматическая привязка XML, YAML, collision-сцены и общих текстур.
- Добавлен batch-отчёт `export_report.json` и manifest на каждую модель.
- Добавлена проверка ссылок GLB и создание Blender-совместимой копии.
- Сохранено исходное UV-развёртывание из SCG без применения YAML `textureTransform.scale` к базовым текстурам.
