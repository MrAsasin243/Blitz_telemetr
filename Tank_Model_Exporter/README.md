# Tanks Blitz Tank Model Exporter

Самостоятельный экспортёр моделей танков Tanks Blitz из ресурсов DAVA (`.sc2` + `.scg`) в glTF Binary (`.glb`). Проект **не зависит от `blitz_map_tool`** и содержит собственные читатели SC2, SCG, KeyedArchive, DDS и PVR.

Поддерживаются два способа запуска:

1. Экспорт одного танка по пути к папке с ресурсами или конкретному файлу `.sc2`.
2. Автоматический поиск и экспорт всех моделей по каталогу `Data/3d/Tanks/Parameters` установленного клиента.

Экспортёр формирует GLB с текстурами и отдельными узлами корпуса, башни, орудия, катков и гусеничных лент там, где такие компоненты присутствуют в исходной сцене. Если игровые XML/YAML найдены, они используются для pivots, диапазонов наводки, подвески и метаданных брони.

## 1. Установка

Требуется Python 3.10 или новее.

**Windows** — открой `install.bat` или выполни в терминале из корня проекта:

```powershell
py -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

**Linux:**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Blender для самой сборки не требуется. Он нужен только для просмотра результата.

## 2. Сборка одного танка

### Вариант A — путь к конкретному SC2

```powershell
python tank_export.py single `
  --tank "D:\TanksBlitz\Data\3d\Tanks\USSR\Object_140.sc2" `
  --tanks-root "D:\TanksBlitz\Data\3d\Tanks" `
  --out "D:\TankExports\Object_140"
```

Экспортёр автоматически:

- находит одноимённый `.scg` рядом со сценой;
- ищет параметры в `Parameters/<nation>/<tank>.yaml`;
- находит XML в `Data/XML/item_defs/vehicles/<nation>/`;
- находит collision-сцену из `resourcesPath.collisionMesh`;
- ищет локальные и общие текстуры внутри каталога игрового клиента.

### Вариант B — путь к распакованной папке танка

```powershell
python tank_export.py single `
  --tank "D:\Work\Object_140" `
  --xml "D:\Work\Object_140\Object_140.xml" `
  --yaml "D:\Work\Object_140\Object_140.yaml" `
  --out "D:\TankExports\Object_140"
```

Папка должна содержать одну однозначно выбираемую визуальную пару `.sc2` / `.scg` и текстуры. Если в папке несколько сцен (например, визуальная, collision и сцены других наций), укажи **точный путь к визуальному `.sc2`**, а не только каталог.

Для архива с отдельной collision-сценой можно указать её явно:

```powershell
--collision "D:\Work\Object_140\ussr-Object_140.sc2"
```

Когда `--tanks-root` не задан и XML/YAML не указаны, экспортёр всё равно соберёт геометрию, но точные pivots и пределы наведения могут отсутствовать.

### Дополнительные параметры одного танка

```text
--max-tex 2048       Максимальная сторона текстуры, в пикселях.
--skin default       Базовый configArchive.
--skin skin          Первый вариант внешнего вида (если он есть в SC2).
--skin skin2         Второй вариант внешнего вида (если он есть в SC2).
--all-skins          Выгрузить базовый, skin и skin2 за один запуск.
--no-armor           Не создавать отдельную collision/armor-модель.
--game-data PATH     Переопределить корень поиска общих текстур.
```

## 3. Сборка всех танков

Укажи корень `Data/3d/Tanks` установленного клиента:

```powershell
python tank_export.py all `
  --tanks-root "D:\TanksBlitz\Data\3d\Tanks" `
  --out "D:\TankExports\All"
```

Допускается передать и более высокий уровень:

```powershell
python tank_export.py all --tanks-root "D:\TanksBlitz\Data" --out "D:\TankExports\All"
```

Экспортёр нормализует путь, сканирует `Parameters/**/*.yaml`, читает `resourcesPath.blitzModelPath`, затем проверяет наличие `.sc2` и `.scg`. Повторяющиеся YAML-записи, ведущие к одной и той же визуальной сцене, объединяются.

Для пробного запуска:

```powershell
python tank_export.py all `
  --tanks-root "D:\TanksBlitz\Data\3d\Tanks" `
  --out "D:\TankExports\Test" `
  --only "Object_140" `
  --limit 1 `
  --max-tex 512
```

Параметры пакетной сборки:

```text
--only TEXT       Оставить модели, в чьём nation/name/пути параметров есть TEXT.
--limit N         Ограничить число найденных моделей; 0 означает без ограничения.
--max-tex N       Максимальный размер встроенных текстур.
--no-armor        Пропустить collision/armor GLB.
--verbose         Напечатать traceback при ошибке конкретной модели.
```

Сбой одной модели не останавливает всю очередь. Ошибки и результаты записываются в `export_report.json`.

## 4. Результаты

Для одного танка:

```text
Object_140/
├── Object_140.glb                 Основная модель + анимационные клипы
├── Object_140_blender.glb         Копия для совместимости со старыми Blender
├── Object_140_armor.glb           Collision-модель, если найдена
├── Object_140_armor.json          Извлечённые значения брони и описание ограничений
├── Object_140_rig.json            Имена узлов, pivots, оси, пределы и параметры
└── build_manifest.json            Результаты встроенной проверки GLB
```

В режиме `all` каждая модель располагается в отдельной подпапке `nation/model`, например:

```text
All/
├── ussr/
│   ├── Object_140/
│   └── IS-7/
├── germany/
│   └── E-100/
└── export_report.json
```

### Какой GLB открывать в Blender

Сначала попробуй `*_blender.glb`. Это совместимая копия без `KHR_animation_pointer` и `KHR_texture_transform`, которые не поддерживаются некоторыми версиями импортёра. Она сохраняет обычные анимации башни, орудия, катков и подвески. Движение UV гусениц в этой копии отключено. Оригинальный `.glb` сохраняет расширения для совместимых просмотрщиков.

В Blender: `File → Import → glTF 2.0 (.glb/.gltf)`.

## 5. Структура проекта

```text
Tank_Model_Exporter/
├── tank_export.py        Удобная точка входа
├── tank_exporter/
│   ├── cli.py             Команды single/all
│   ├── discovery.py       Поиск параметров, моделей и collision-сцен
│   ├── dava_io.py         Читатели SFV2, KeyedArchive v1/v2 и SCPG
│   ├── texture_io.py      DDS, PVR декодеры
│   ├── exporter.py        Геометрия, материалы, rig и GLB
│   └── gltf_tools.py      Проверка GLB и Blender-совместимая копия
├── scripts/
├── tests/
├── examples/
├── requirements.txt
├── install.bat
├── run_single.bat
└── run_all.bat
```

В проекте нет абсолютных путей к пользовательской установке игры. Все пути передаются параметрами командной строки.

## 6. Что экспортируется

- DAVA SC2 scene hierarchy и SCG PolygonGroup geometry;
- base color, normal, packed roughness/metalness и AO, если эти текстуры объявлены в материале и найдены на диске;
- вспомогательные UV-каналы и tangent basis, если они присутствуют в SCG;
- узлы корпуса, выбранной башни, орудия, катков и лент, когда они распознаются по именам игровых сущностей;
- XML pivots и limits, если их удалось сопоставить с выбранными turret/gun моделями;
- анимационные клипы для поворота башни, наклона орудия, катков, демонстрационного перемещения подвески и UV-scroll гусениц;
- отдельная collision-модель корпуса/башни/орудия, если она объявлена ресурсами и содержит соответствующие компоненты.

Экспортёр сохраняет нераспознанные видимые render nodes как отдельные статические узлы, вместо того чтобы молча их пропускать.

## 7. Известные ограничения

1. Это экспорт геометрии и игровых материалов, а не точная копия игрового render pipeline. Игровая проекционная камуфляжная окраска, Dirt/Mask shader и спецэффекты не воспроизводятся полностью.
2. Если в клиентской сцене нет XML/YAML или они не сопоставились с моделью, pivots будут приближёнными/нулевыми. Для некоторых конфигураций с несколькими башнями и орудиями нужен отдельный выбор модуля.
3. Демонстрационная подвеска двигает катки независимо; полного физического расчёта подвески, натяжения и звеньев гусениц пока нет.
4. Collision GLB экспортирует доступные collision-компоненты. Значения `armor_N` сохраняются как метаданные; покомпонентное окрашивание бронелистов возможно только при наличии соответствующего face-to-zone mapping в исходных ресурсах.
5. В некоторых танках могут встречаться дополнительные vertex formats, skinned meshes, state switchers и сложные render batches. Такие случаи проверяются отчётом и могут требовать расширения парсера. Ошибки отдельных моделей не прерывают batch.
6. Обычный `.glb` использует `KHR_animation_pointer` для UV-scroll гусениц. Для Blender предназначен отдельный `*_blender.glb`, где эта функция отключена ради импорта.

## 8. Диагностика

Проверить все GLB в каталоге:

```powershell
python scripts/validate_outputs.py "D:\TankExports\All"
```

Встроенная проверка проверяет длины GLB чанков, JSON, ссылки на буферы/accessors/mesh/material/node, animation samplers и JSON Pointer для `KHR_animation_pointer`.

Если модель не найдена в batch, проверь:

- что `--tanks-root` указывает на `Data/3d/Tanks`, `Data/3d` или `Data`;
- что внутри есть `Parameters`;
- что `resourcesPath.blitzModelPath` из YAML указывает на существующие `.sc2` и `.scg`;
- что ресурсы клиента распакованы и доступны на чтение.

Если текстуры не найдены, проверь `missingTextures` в `*_rig.json` и наличие соответствующих `.dx11.dds` или `.dx11.pvr` в игровом Data.

## 9. Заметка о ресурсах игры

Проект не содержит игровые ресурсы, DLL, архивы клиента или готовую коллекцию моделей. Передавай пути к своей локальной установке/распакованным ресурсам. Результирующие GLB и их текстуры создаются локально на твоём компьютере.

## Формат входных файлов

Все ресурсы подаются уже распакованными.
