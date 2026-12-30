Полная документация: DOCUMENTATION.md

УСТАНОВКА (один раз)
  Распакуйте архив в отдельную папку, откройте в ней командную строку:
  pip install -r requirements.txt

КАРТА С ТЕКСТУРАМИ
  python textured.py "путь\Data\3d\Maps" --maps-yaml "путь\maps.yaml" --map rudniki -o rudniki.glb

  Папка 00_global_content должна лежать внутри Maps, иначе добавьте --global-dir "путь".
  --grass 0      без травы
  --max-tex 512  меньше файл и расход видеопамяти

ПРОСМОТР
  Откройте viewer.html в браузере и выберите .glb (нужен интернет).
  Или Blender: File - Import - glTF 2.0, режим Material Preview.

ПРОХОДИМОСТЬ
  python passability.py "путь\Data\3d\Maps\06_rudniki_rd" -o pass_rudniki --variant rd0



ВСЕ КАРТЫ СРАЗУ
  python batch.py "путь\Data\3d\Maps" --maps-yaml "путь\maps.yaml" -o out
  Отчёт: out\report.txt, подробности: out\<карта>\log.txt

ЦВЕТНАЯ МОДЕЛЬ БЕЗ ТЕКСТУР (batch.py делает её сам, в out\<карта>\schema)
  python schema.py "путь\папка_карты" -o out --zone all
  тёмно-красный - неразрушаемое, оранжевый - разрушаемое, тёмно-зелёный - деревья,
  салатовый - кусты, розовый - невидимые барьеры. Спавны: зелёный и красный круги.
  Красная стена - граница режима. Флаги: золотой - база; A красный, B жёлтый, C синий, D фиолетовый.

ПЕРЕДЕЛАТЬ КАРТЫ, ГДЕ НЕ ХВАТИЛО ТЕКСТУР
  python batch.py "путь\Maps" --maps-yaml "путь\maps.yaml" -o out --redo-missing
