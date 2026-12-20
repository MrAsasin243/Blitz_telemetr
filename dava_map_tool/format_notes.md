# DAVA / WoT Blitz «Malinovka» — формат файлов и результаты (12_malinovka_ma.*)

Репозиторий: BlitzModder/dava.engine, ветка development, коммит 0c7a16e (19.02.2018). Движок СТАРШЕ файлов:
- `KeyedArchive::Load` (Sources/Internal/FileSystem/KeyedArchive.cpp) принимает только KA v1 → .sc2 (KA v2) штатным кодом не читается.
- Расширение .scg / сигнатура SCPG в репозитории отсутствуют (grep по Sources, Modules, Programs).
Следствие: стратегии A/B (штатный загрузчик/инструменты) не применимы без доработки движка; использован самостоятельный парсер.
Сборка движка и штатных программ (ColladaConverter, ResourceEditor и т.д.) НЕ пробовалась; их возможности экспорта НЕ проверены.

## .heightmap  [подтверждено кодом Heightmap::Load/GetPoint и экспериментом]
int32 size(512), int32 tileSize(16), uint16 LE size*size, тайлами tileSize², тайлы row-major.
z = bbox.min.z + h/65535*(bbox.max.z-bbox.min.z); x = min.x + i/size*(max.x-min.x) (i — столбец), y аналогично (j — строка).
Проверка: гладкость 109/106 против 184/2685 без тайлов; рельеф 8.48…38.18 м; корреляция высот объектов с рельефом 0.87 (перевороты/swap хуже).
bbox из Landscape RenderObject в .sc2: (-300,-300,0)…(300,300,60).

## .scg  [подтверждено экспериментом; в исходниках формата нет]
'SCPG', u32 version=1, u32 count, u32 count, затем count KeyedArchive v1 (##name=PolygonGroup, #id (8 байт u64 LE), vertexFormat, vertexCount,
indexCount, indexFormat(0=u16), packing(0), rhi_primitiveType(1=список треугольников, 2=список линий), vertices, indices).
Раскладка вершины — Render/RenderBase.h eVertexFormat + PolygonGroup::UpdateDataPointersAndStreams:
pos, normal, color, uv0..3, tangent, binormal, hard_joint, pivot4, pivot3, flex, angle_sincos, joint_idx, joint_w, cube0..3.
251 группа, 141 247 вершин, 232 202 индекса, ошибок нет. 5 нормалей NaN (группа 724274022) — дефект исходных данных, заменены на (0,0,1).

## .sc2  [восстановлено экспериментально]
Заголовок: 'SFV2', i32 version=50 (ИСПРАВЛЕНО: ранее ошибочно указывалось 22; движок из репозитория знает максимум 23), i32 nodeCount(901); KA v1 версий-тегов (пустой, 8 байт); дескриптор (size=20, fileType=1, +16 байт);
далее КОРНЕВОЙ KA v2 со смещения 0x2c (парсится ровно до EOF 0x59de3e):
- 'KA' u8 ver=2, u8 flag=0, u32 N(3937), N*(u16 len + utf8), N*u32 hash — хеш каждой строки (функция хеширования НЕ определена; не требуется, хеши хранятся в файле);
- u32 count, затем элементы: u32 key_hash, variant.
- вложенный архив (type 8): u32 len, 'KA' ver=2 flag=1 u32 count items; 'KA' 02 FF = пустой.
- variant: u8 type, типы 0..25 как eVariantType; строки (4,18,20) = u32 hash → таблица; 27 = массив (u32 n + variants); 29 = Transform (pos3f, scale3f, quat4f xyzw, 40 байт).
  Типы 26 и 28 не встречены.
Корень: #dataNodes (6198: NMaterial 3437, ParticleEmitterNode 2755, AnimationData 5, SceneRenderConfig 1), #hierarchy (901 корень; дети в '#hierarchy'),
#sceneComponents/#sceneComponentSets. Сущность: name, id, flags, visibility, components{comp.typename: ...}.
Геометрия: RenderComponent.rc.renderObj{##name: Mesh|SpeedTreeObject|Landscape|MapBorderRenderObject|VegetationRenderObject; ro.batchCount; ro.batches{'0000':{rb.datasource=#id группы в .scg,
rb.nmatname=#id NMaterial, rb.aabbox}}; rb{i}.lodIndex}. Ссылки rb.datasource → .scg: 3321/3321 найдены, 251/251 групп использованы.
Материал: NMaterial{materialName, fxName, textures{имя: путь .tex}} — сами .tex в данных нет.

## Координаты  [код + эксперимент]
Z вверх; правосторонняя (Matrix4::BuildLookAtMatrix: камера смотрит вдоль -Z, x = up × z). Matrix4 хранит векторы-строки (translation в _30.._32),
Quaternion::GetMatrix даёт транспонированную стандартную матрицу → эффективное вращение = стандартное R(q)·p (x,y,z,w).
world = parent·local, T·R·S: макс. ошибка 1.2e-5 на 2693 сущностях. Единицы — метры (рельеф 600 м). Конвертация осей для Blender не нужна.

## Правила экспорта
LOD: батчи с lodIndex ∈ {0,-1} (switchIndex в данных отсутствует). Невидимые (ro.flags без бита 1, «… State 1», 369 объектов — разрушенные состояния) → скрытая коллекция.

## Результаты проверок (validate_export.py, GLB через trimesh)
2693 сущности; 1570 экземпляров мешей LOD0 (1201 видимых); 152 уникальные группы (97 474 вершин, 165 329 индексов); все индексы в диапазоне, NaN/Inf нет;
terrain.bin vs heightmap: макс. расхождение 1.9e-6; GLB: габариты совпадают с расчётом, 60 случайных объектов — ошибка мировых вершин 1.8e-6.
Габариты (видимое, Z-up): x∈[-622,622], y∈[-794,695], z∈[-31,155] — включая дальний фон (mountains.sc2, env_ma_ice01_*), играбельная область ±300.

## НЕ сделано / не проверено
- Запуск импортёра в самом Blender (там нет Blender): проверены numpy-часть и поток управления на заглушке bpy; GLB-путь проверен trimesh, но не Blender.
- Текстуры (.tex) отсутствуют во входных файлах; пути лежат в материалах (custom properties). Переворот V у UV (v→1-v в импортёре) — гипотеза без текстур.
- Материалы общих мешей: у инстансов одной группы с разными материалами в Blender сохраняется материал первого экземпляра.
- Деревья: статическая поза (только pos); pivot4/flex/angle (ветровая анимация) не используются; billboard-LOD не обрабатываются.
- VegetationRenderObject (3, трава по карте распределения), частицы (ParticleEmitterNode), звук, освещение, вода/небо — не восстанавливались.
- Ландшафт: сетка 512×512 по правилу движка (правая/верхняя кромка не замкнута: последняя вершина в 298.83); тайловая LOD-структура Landscape движка не воспроизводится.
- Штатные инструменты движка не собирались.
