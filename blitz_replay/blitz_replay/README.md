# blitz_replay — декодер реплеев WoT Blitz

Разбирает файлы `.tbreplay` в структурированные данные: игроки, движение, выстрелы,
попадания, урон, убийства, захват баз, трассеры, разрывы снарядов, разрушения объектов.
Без внешних зависимостей, только стандартная библиотека. Нужен **Python 3.10+**
(используются `dataclass(slots=True)` и `X | None`).

Формат реплея описан в [FORMAT.md](FORMAT.md): что расшифровано и насколько это проверено.
Что делать с **новой версией клиента**: [../blitz_schema/README.md](../blitz_schema/README.md)
и раздел [«Новые версии клиента»](#новые-версии-клиента) ниже.

## Содержание

1. [Быстрый старт](#быстрый-старт)
2. [Командная строка](#командная-строка)
3. [Что получается на выходе](#что-получается-на-выходе)
4. [Использование из Python](#использование-из-python)
5. [Архитектура](#архитектура)
6. [Как это работает: поток данных](#как-это-работает-поток-данных)
7. [Ключевые понятия и подводные камни](#ключевые-понятия-и-подводные-камни)
8. [Внедрение в большую программу](#внедрение-в-большую-программу)
9. [Как расширять](#как-расширять)
10. [Новые версии клиента](#новые-версии-клиента)
11. [Тесты](#тесты)
12. [Известные ограничения](#известные-ограничения)

---

## Быстрый старт

```bash
# из корня репозитория (там, где лежит папка blitz_replay)
python -m blitz_replay путь/к/реплеям -o результат
```

Откройте `результат/<имя реплея>/summary.md`: краткий отчёт по бою. Остальное — CSV и
`battle.json` в той же папке.

## Командная строка

```
python -m blitz_replay [пути ...] [-o ПАПКА] [-r] [опции]
```

| Аргумент | Что делает |
|---|---|
| `пути` | файлы `.tbreplay` и/или папки. По умолчанию текущая папка |
| `-o`, `--out` | папка результатов (по умолчанию `replay_out`) |
| `-r`, `--recursive` | искать реплеи во вложенных папках |
| `--no-movement` | не писать `movement.csv` (самый большой файл) |
| `--turret` | писать `turret.csv` (повороты башни) |
| `--visibility` | писать `visibility.csv` (отметки видимости) |
| `--tracer-paths` | писать `tracer_paths.csv` (точки траектории каждого снаряда) |
| `--no-combined` | не писать общие `all_battles.csv` / `all_players.csv` |
| `--quiet` | не печатать отчёт по каждому бою |

Код возврата: `0` — всё разобрано, `1` — были ошибки в отдельных реплеях (остальные
обработаны), `2` — реплеи не найдены. Битый реплей не прерывает пачку.

Память не растёт с числом реплеев: каждый бой выгружается на диск сразу после разбора
и не хранится (см. [Внедрение](#внедрение-в-большую-программу)).

## Что получается на выходе

Для каждого реплея создаётся папка `<out>/<имя файла без расширения>/`:

| Файл | Содержимое |
|---|---|
| `summary.md` | читаемый отчёт: игроки, убийства, захват баз, снаряды, разрушения, сверка с результатами |
| `battle.json` | всё сразу в одном JSON (игроки, события, арена-события, диагностика, сверка) |
| `players.csv` | по строке на танк: статистика по реплею и колонки `br_*` из `battle_results.dat` |
| `shots.csv` | выстрелы |
| `hits.csv` | записи попаданий |
| `tracers.csv` | **один снаряд — одна строка**: откуда, куда, чем закончился |
| `bursts.csv` | разрывы снарядов не по танку (земля, объекты) |
| `tracer_paths.csv` | точки траектории снарядов (по флагу `--tracer-paths`) |
| `damage.csv` | события урона, выведенные из падения HP |
| `kills.csv` | убийства |
| `bases.csv` | действия по захвату баз |
| `score.csv` | счёт команд |
| `destruction.csv` | разрушенные объекты карты |
| `movement.csv`, `turret.csv`, `visibility.csv` | потоки положения, башни, видимости |
| `timeline.csv` | общая хронология: выстрелы, попадания, разрывы, урон, убийства, разрушения, базы |

В корне `<out>`: `all_battles.csv` (строка на бой) и `all_players.csv` (строка на танк по
всем боям).

Кодировка CSV — UTF-8 с BOM (`utf-8-sig`), чтобы Excel сразу открывал кириллицу. Числа с
точкой, разделитель — запятая.

### Колонки файлов

(Список сгенерирован из кода.)

**`players.csv`**

`entity_id`, `account_id`, `nickname`, `team`, `team_label`, `tank_id`, `is_recorder`, `initial_hp`, `final_hp`, `destroyed`, `death_time`, `killer`, `first_seen`, `last_seen`, `damage_dealt`, `damage_received`, `self_damage`, `kills`, `deaths`, `kills_confirmed`, `shots`, `hits`, `penetrations`, `hit_damage_potential`, `hit_damage_applied`, `distance_m`, `br_damage_dealt`, `br_damage_received`, `br_shots`, `br_hits`, `br_spotting_assist`, `br_tracking_assist`, `br_xp`, `br_credits`, `br_mileage`

**`shots.csv`**

`time`, `shooter_id`, `shooter`, `projectile_id`, `flags`, `origin_x`, `origin_y`, `origin_z`, `velocity_x`, `velocity_y`, `velocity_z`, `gravity`, `speed`, `tail_hex`, `packet_index`

**`hits.csv`**

`time`, `shooter_id`, `shooter`, `victim_id`, `victim`, `potential_damage`, `applied`, `params_hex`, `extra_hex`, `packet_index`

**`tracers.csv`**

`shot_time`, `shooter_id`, `shooter`, `projectile_id`, `outcome`, `victim_id`, `victim`, `applied`, `potential_damage`, `origin_x`, `origin_y`, `origin_z`, `end_x`, `end_y`, `end_z`, `end_time`, `flight_time_s`, `distance_m`, `has_impact_record`

**`tracer_paths.csv`** (опция `tracer_paths`)

`projectile_id`, `shooter`, `step`, `x`, `y`, `z`

**`bursts.csv`**

`time`, `shooter_id`, `shooter`, `projectile_id`, `x`, `y`, `z`, `flight_time_s`, `distance_m`, `has_impact_record`, `impact_flags_hex`, `normal_x`, `normal_y`, `normal_z`

**`damage.csv`**

`time`, `attacker_id`, `attacker`, `victim_id`, `victim`, `damage`, `hp_before`, `hp_after`, `kind`, `synthetic`, `estimated`, `note`, `hit_time`, `hit_potential_damage`, `hit_applied`, `packet_index`

**`kills.csv`**

`time`, `victim_id`, `victim`, `killer_id`, `killer`, `assistant_id`, `assistant`, `packet_index`

**`bases.csv`**

`time`, `base`, `action`, `progress`, `capturing_team`, `capturing_label`, `owner_team`, `owner_label`, `packet_index`

**`score.csv`**

`time`, `team`, `team_label`, `points`

**`destruction.csv`**

`time`, `chunk_entity`, `chunk_x`, `chunk_z`, `code_hex`, `raw_hex`, `shell_projectile_id`, `shell_shooter`, `packet_index`

**`movement.csv`** (опция `movement`)

`time`, `entity_id`, `entity`, `is_camera`, `x`, `y`, `z`, `yaw_deg`, `pitch_deg`, `roll_deg`, `error_x`, `error_y`, `error_z`, `volatile`

**`turret.csv`** (опция `turret`)

`time`, `entity_id`, `entity`, `raw`, `yaw_rad`, `yaw_deg`

**`visibility.csv`** (опция `visibility`)

`time`, `entity_id`, `entity`, `visible`

**`timeline.csv`**

`time`, `kind`, `actor_id`, `actor`, `target_id`, `target`, `value`, `details`

**`all_battles.csv`**

`file`, `arena_id`, `map`, `version`, `duration_s`, `winner_team`, `winner`, `finish_reason`, `results_available`, `players`, `shots`, `hits`, `damage_events`, `kills`, `damage_dealt_replay`, `damage_dealt_results`, `damage_received_replay`, `damage_received_results`, `self_damage`, `reconciled_damage_events`, `recorder`, `recorder_damage_dealt`, `recorder_damage_received`, `recorder_kills`, `tracer_hits`, `tracer_bursts`, `base_captures`, `destroyed_objects`

**`all_players.csv`**

`file`, `arena_id`, `map`, `entity_id`, `account_id`, `nickname`, `team`, `team_label`, `tank_id`, `is_recorder`, `damage_dealt`, `damage_received`, `self_damage`, `kills`, `deaths`, `shots`, `hits`, `penetrations`, `distance_m`, `br_damage_dealt`, `br_damage_received`, `br_shots`, `br_hits`, `br_spotting_assist`, `br_tracking_assist`, `br_xp`, `br_credits`, `br_mileage`

### Значения, которые нужно знать

- **`team`** — номер команды из реплея (1 или 2). **`team_label`** — «союзники» /
  «противники» относительно игрока, записавшего реплей. Если игрок не определён, пишется
  «команда N».
- **`tracers.outcome`**: `tank` — найдена запись попадания в танк; `ground_or_object` —
  точка конца трассы есть, а попадания в танк нет; `no_end_point` — точка конца трассы не
  записана. Земля это или постройка, по реплею не различить.
- **`damage.kind`**: `shot`, `fire`, `ram`, `self`, `destroy` (служебное событие
  уничтожения). `estimated=1` означает, что урон восстановлен по `battle_results.dat`
  (см. [подводные камни](#ключевые-понятия-и-подводные-камни)).
- **`bases.action`**: `capture_start`, `capture_progress`, `progress_lost` (очки сбили,
  но захват идёт), `capture_reset` (прогресс обнулился), `captured` (база захвачена
  командой из `owner_team`). `progress` — 0..100.
- **`bases.base`**: буква по порядку индекса базы (0=A, 1=B, 2=C). Соответствие буквам
  на миникарте **не проверялось**.
- **`destruction.csv`**: `chunk_x`, `chunk_z` — номер сектора 100×100 м
  (`floor(координата / 100)`), `code_hex` — первый байт записи, `raw_hex` — вся запись.
  Тип объекта не расшифрован.
- **`br_*` колонки** — значения из `battle_results.dat`. `br_xp` — опыт, `br_mileage` — пробег в метрах
  (его можно сверить с `distance_m`). Раньше в `br_xp` по ошибке попадал именно пробег.
- **Арена-события в `battle.json`**: поле `kind` — имя сообщения из схемы клиента
  (`strategic_point_status`, `win_points`, `vehicle_killed`, `reload_time` и т. д.).
- **Координаты** — метры, ось Y вертикальная. Начало координат зависит от карты.

## Использование из Python

```python
from blitz_replay import parse_replay

battle = parse_replay("20261219_2301_....tbreplay")

print(battle.meta["mapName"], battle.duration, battle.winner_team)
print(battle.finish_reason_name)              # «уничтожение команды»

me = battle.recorder                           # VehicleState игрока записи (или None)
print(me.nickname, me.damage_dealt, me.kills)

for state in battle.vehicle_list():            # все танки в бою
    print(state.nickname, state.team, state.damage_dealt)

for item in battle.projectiles:                # трассеры
    if item.outcome == "ground_or_object":
        print(item.end_position, item.flight_time)

for b in battle.base_events:                   # захват баз
    print(b.time, b.name, b.action, b.progress)

print(battle.name_of(battle.events.shots[0].shooter))   # id -> ник
```

### Главный объект: `ReplayBattle`

`parse_replay(path)` возвращает `ReplayBattle` (`battle.py`):

| Поле / свойство | Что это |
|---|---|
| `meta` | `meta.json` из архива (dict) |
| `header` | `ReplayHeader`: версия клиента, хэш, смещение пакетов |
| `results` | `BattleResults` из `battle_results.dat` или `None` |
| `roster` | `{entity_id: RosterEntry}` — игроки из арена-события |
| `vehicles` | `{entity_id: VehicleState}` — танки с накопленной статистикой |
| `events` | `ParsedEvents` — сырые типизированные события (см. ниже) |
| `damage_events` | `list[DamageEvent]` — урон, выведенный из HP |
| `projectiles` | `list[Projectile]` — снаряды с исходом |
| `base_events` | `list[BaseEvent]` — захват баз |
| `destructions` | `list[DestructionInfo]` — разрушения, с привязкой к снаряду |
| `validation` | словарь сверки с `battle_results.dat` |
| `warnings` | предупреждения разбора |
| `recorder`, `recorder_account`, `recorder_team` | кто записал реплей |
| `winner_team`, `finish_reason(_name)`, `duration`, `arena_unique_id` | итоги боя |
| `name_of(id)`, `team_of(id)`, `team_label(team)` | вспомогательные методы |

### `ParsedEvents` — сырые события

Списки в порядке появления в реплее. У каждого события есть `time` (секунды от начала
записи) и `packet_index`.

`movements`, `turret_yaws`, `health` (кадры HP), `health_snapshots`, `visibility`,
`shots`, `projectile_points`, `impacts`, `hits`, `kills`, `kill_confirmations`,
`score_ticks`, `arena_events`, `destructions`, `battle_end`, а также диагностика:
`undecoded`, `packet_type_counts`, `method_counts`, `shot_packets`, `duplicate_shots`,
`parse_errors`.

Используйте `events` для сырых данных, а `projectiles`, `damage_events`, `vehicles`,
`base_events` — когда нужны уже связанные и посчитанные.

### Экспорт из кода

```python
from blitz_replay.export import export_battle, battle_to_dict, battle_summary

data = battle_to_dict(battle)                    # dict, пригодный для json.dumps
export_battle(battle, "out/my_battle", turret=True)   # те же файлы, что делает CLI
row = battle_summary(battle)                     # небольшой dict с итогами боя
```

## Архитектура

```
blitz_replay/
  __main__.py, cli.py     запуск и аргументы
  archive.py              открывает .tbreplay (ZIP): data.replay, meta.json, battle_results.dat
  stream.py               заголовок data.replay и итератор пакетов (Packet)
  protocol.py             константы: номера пакетов, методов, свойств, арена-событий
  models.py               датаклассы событий и ParsedEvents
  events.py               таблицы обработчиков: байты пакета -> события
  proto.py                минимальный разборщик protobuf
  arena.py                арена-события (protobuf): ростер, убийства, захват базы, счёт
  pickle_safe.py          безопасный разбор battle_results.dat (без выполнения pickle)
  results.py              battle_results.dat -> BattleResults
  vehicles.py             VehicleState и подсчёт статистики
  damage.py               урон по падению HP, привязка попаданий, слитые кадры
  objectives.py           захват баз: состояния -> действия
  world.py                снаряды (трассеры), разрывы, разрушения объектов
  validation.py           сверка с battle_results.dat
  versions.py             список версий клиента, для которых декодер проверен
  battle.py               parse_replay(): собирает всё в ReplayBattle
  export/
    tables.py             CSV-таблицы (заголовок + функция строк)
    timeline.py           timeline.csv
    summary.py            summary.md
    jsonout.py            battle.json
    combined.py           all_*.csv и итоги боя
    csvio.py              запись CSV
```

Принципы:

- **Один модуль — одна ответственность.** Разбор байтов (`events.py`, `arena.py`) ничего
  не знает о статистике; статистика (`vehicles.py`, `damage.py`) ничего не знает о CSV;
  экспорт читает готовый `ReplayBattle`.
- **Таблицы вместо длинных `if/elif`.** Новый тип пакета, метод или CSV добавляется
  строкой в таблицу (см. [Как расширять](#как-расширять)).
- **Неизвестное не теряется молча.** Пакеты без обработчика считаются в
  `events.undecoded`, ошибки длины — в `events.parse_errors`.
- **Нет глобального состояния.** `parse_replay` — чистая функция от пути к файлу.

## Как это работает: поток данных

```
.tbreplay (ZIP)
  ├─ data.replay ──► stream.iter_packets ──► events.parse_events ──► ParsedEvents
  ├─ battle_results.dat ──► pickle_safe ──► results ──────────────► BattleResults
  └─ meta.json ───────────────────────────────────────────────────► meta

ParsedEvents + BattleResults
  ├─ arena.roster_from_events ─► roster
  ├─ vehicles.merge_vehicles   ─► vehicles (ростер + результаты)
  ├─ damage.derive_damage      ─► damage_events (падение HP)
  ├─ damage.attach_hits        ─► к урону привязаны попадания
  ├─ vehicles.apply_kills      ─► убийства, смерти
  ├─ damage.reconcile_merged_damage ─► восстановление слитых кадров
  ├─ vehicles.compute_stats    ─► выстрелы, попадания, урон по игрокам
  ├─ world.link_projectiles    ─► снаряды: выстрел + конец трассы + попадание
  ├─ objectives.base_timeline  ─► захват баз
  ├─ world.link_destructions   ─► разрушения (+ снаряд рядом)
  └─ validation.build_validation ─► сверка с результатами
                                     ▼
                               ReplayBattle ──► export/*
```

Порядок шагов в `battle.parse_replay()` важен: например, привязка попаданий к урону идёт до
подсчёта убийств.

## Ключевые понятия и подводные камни

**Время.** `time` — «часы» пакета в секундах. Выстрел, запись попадания и точка конца
трассы приходят **в один и тот же тик**, поэтому разность их меток всегда ≈ 0. Время
полёта снаряда считается по физике (`Projectile.flight_time`).

**Урон считается по падению HP**, а не по записям попаданий. Запись попадания
(`Hit`) хранит «потенциальный» урон, а применённый видно только по обновлению HP. Поэтому
`damage_events` — главный источник урона, а `hits` его дополняют (`DamageEvent.hit`).

**Слитые кадры HP.** Иногда два попадания приходят одним обновлением HP с одним
атакующим. Если `battle_results.dat` однозначно показывает, кому принадлежит остаток, он
приписывается второму игроку с пометкой `estimated`. Без `battle_results.dat` этого не
происходит.

**Сверка (`validation`).** Суммарный и по-игроковый урон из реплея сравнивается с
`battle_results.dat`. На всех проверенных реплеях совпадает. Если
`results_available = False`, сверять не с чем: это не ошибка.

**Трассеры.** Баллистика: `y = y0 + vy·t − g·t²/2`, `x` и `z` линейно. Модель проверена
на реплеях: у 349 из 368 снарядов высота в точке разрыва совпала с записанной в пределах
0.5 м (у попаданий в танк 299 из 306). Остальные — вероятно рикошеты и отражения.

**Дубли выстрелов.** Один выстрел может прийти дважды. `events.shots` уже очищен
(остаётся вариант с известным стрелком), число дублей — в `events.duplicate_shots`.

**Безопасность.** `battle_results.dat` — pickle, но интерпретатор pickle **не
используется**: читается только ожидаемая структура. Можно открывать чужие файлы.

## Внедрение в большую программу

### Минимальная интеграция

```python
from blitz_replay import parse_replay
from blitz_replay.export import battle_to_dict

battle = parse_replay(path)           # исключения: ValueError и его наследники
payload = battle_to_dict(battle)      # JSON-совместимый dict
```

Исключения разбора — наследники `ValueError` (`ReplayArchiveError`, `ReplayStreamError`,
`ProtoError`, `PickleFormatError`, `BattleResultsError`). Ловите `ValueError` вокруг
`parse_replay`. Нестрашные проблемы (нет `battle_results.dat`, неожиданная длина пакета)
попадают в `battle.warnings` и `events.parse_errors` и не прерывают разбор.

### Память — главное правило для пакетной обработки

Один разобранный бой занимает порядка десяти мегабайт (основная часть — `movements`).
**Не складывайте `ReplayBattle` в список.** Обрабатывайте и выбрасывайте:

```python
for path in paths:
    battle = parse_replay(path)
    save_somewhere(battle_summary(battle))   # только то, что нужно потом
    del battle
```

Если нужны общие таблицы по многим боям — используйте `CombinedWriter`, он дописывает
строки по одному бою:

```python
from blitz_replay.export import CombinedWriter, export_battle

with CombinedWriter("out") as combined:
    for path in paths:
        battle = parse_replay(path)
        export_battle(battle, f"out/{path.stem}")
        combined.add(battle)
```

Измерение: 200 реплеев — пик памяти 36 МБ (старая версия с накоплением — 1.9 ГБ).

### Параллельный разбор

`parse_replay` не использует глобальное состояние, поэтому подходит для процессов.
Возвращайте из воркера **маленький** результат, а не `ReplayBattle`:

```python
from concurrent.futures import ProcessPoolExecutor
from blitz_replay import parse_replay
from blitz_replay.export import battle_summary

def work(path):
    return battle_summary(parse_replay(path))

if __name__ == "__main__":
    with ProcessPoolExecutor() as pool:
        rows = list(pool.map(work, paths))
```

(Проверено на 5 реплеях с 2 процессами; на большой пачке производительность не мерили.)

### Что брать для типовых задач

| Задача | Откуда |
|---|---|
| Итоги боя, победитель, длительность | `battle.winner_team`, `battle.duration`, `battle_summary(battle)` |
| Статистика игрока | `battle.vehicles[eid]` (`damage_dealt`, `kills`, `shots`, ...) |
| Кто кого и когда ударил | `battle.damage_events` |
| Положение танков по времени | `battle.events.movements` |
| Траектории снарядов | `battle.projectiles`, `Projectile.trajectory(n)` |
| Куда попали снаряды мимо танков | `battle.projectiles` с `outcome == "ground_or_object"` |
| Захват баз | `battle.base_events` |
| Разрушения на карте | `battle.destructions` |
| Всё одним JSON | `battle_to_dict(battle)` |

### Свой формат вывода

Экспорт отделён от разбора. Чтобы писать в базу данных, не трогайте `export/`:
возьмите `ReplayBattle` и разложите поля сами. Чтобы добавить свой CSV, см. ниже.

### Что нужно учесть при встраивании

- Совместимость версий: проверено на клиенте `26.12.1_ruby` (5 реплеев, 3 карты).
  Для других версий возможны изменения формата — смотрите `battle.warnings`,
  `events.parse_errors` и `events.undecoded`.
- Нужна **своя привязка координат к карте** (миникарты лежат в репозитории), её в
  `blitz_replay` нет: пересчёт игровых координат в пиксели миникарты не проверялся.
- Имена танков по `tank_id` в реплее не хранятся: есть только числовой `tank_id` (и
  `playerVehicleName` в `meta.json` для игрока записи). Справочник нужен отдельно.

## Как расширять

### Новый метод сущности (например, появилось новое событие)

1. Определите модель в `models.py` и добавьте список в `ParsedEvents`.
2. Добавьте константу номера метода в `protocol.py`.
3. В `events.py` опишите `struct.Struct` формата и функцию-обработчик
   `_on_xxx(events, packet, entity, body)`.
4. Зарегистрируйте в `METHOD_HANDLERS`: `{номер: (ожидаемая_длина, обработчик)}`.
   Длина `None` — любая.

Если длина не совпала, пакет не падает, а попадает в `events.undecoded`.

### Новое арена-событие

В `arena.py` напишите функцию `_my_event(fields) -> dict`, зарегистрируйте её в
`_DECODERS` по номеру типа и добавьте имя в `_EVENT_KINDS`. Для разбора полей есть
`_int(fields, номер, по_умолчанию)` и `_float`. **Помните:** protobuf не передаёт нули, и
отсутствие поля означает 0 (так устроен `base` и `progress` у захвата).

### Новый CSV

В `export/tables.py` добавьте функцию-генератор строк с декоратором:

```python
@table("my_table.csv", ["time", "who", "value"])
def my_table(battle):
    for e in battle.events.shots:
        yield [f"{e.time:.3f}", battle.name_of(e.shooter), e.speed]
```

Необязательный флаг: `@table(..., option="my_flag")`, затем передать `my_flag=True` в
`export_battle` (и при желании добавить аргумент в `cli.py`).

### Новая строка в `timeline.csv`

В `export/timeline.py` добавьте блок в `_entries()` и номер порядка в `ORDER` (порядок
внутри одного тика).

## Новые версии клиента

Клиент обновляется, и формат реплея может поменяться. Чтобы не гадать, у проекта есть
отдельный инструмент **`blitz_schema`** (папка рядом с `blitz_replay`). Он достаёт
описание протокола прямо из `tanksblitz.exe` нужной версии, сравнивает его с предыдущей
и проверяет, что предположения декодера всё ещё верны. Искусственный интеллект для этого
не нужен.

```bash
pip install -r blitz_schema/requirements.txt          # один раз
python -m blitz_schema extract путь/к/tanksblitz.exe  # схема новой версии -> schemas/<версия>/
python -m blitz_schema diff 26.12.1_ruby <новая>      # что изменилось
python -m blitz_schema check <новая> --approve        # подходит ли декодер
```

Если версии реплея нет в `blitz_replay/verified_versions.json`, при разборе в
`battle.warnings` (и в конце `summary.md`) появляется предупреждение. Подробная
инструкция и что делать, если проверка не прошла, — в
[blitz_schema/README.md](../blitz_schema/README.md).

## Тесты

```bash
python -m unittest discover tests_blitz_replay
python -m unittest discover tests_blitz_schema
```

Юнит-тесты (захват баз, разрушения, баллистика, исходы снарядов) работают на
синтетических данных. Интеграционный тест читает реальные реплеи по пути из переменной
`BLITZ_REPLAYS` (glob, по умолчанию `/mnt/user-data/uploads/*.tbreplay`); если файлов нет —
пропускается.

Проверка регрессий при рефакторинге: прогнать старую и новую версию на одних и тех же
реплеях и сравнить CSV (`cmp`). Так проверялся этот рефакторинг: `players`, `shots`,
`hits`, `damage`, `kills`, `movement`, `turret`, `visibility` совпали побайтно.

## Известные ограничения

- **Разрушения**: известен только сектор 100×100 м и код записи. Тип объекта и точное
  место не расшифрованы. Связь «разрушение ↔ снаряд» срабатывает редко (3 из 36 в
  одном из тестовых боёв), в основном это, по-видимому, таран.
- **`ground_or_object`** объединяет землю, здания и прочее.
- **Часть арена-событий** (`observed_status`, `game_mode_data`, `battle_hints_info`,
  `battle_chat_config`) выгружается сырыми полями protobuf: имена полей известны из схемы
  (`schemas/<версия>/proto/UpdateArena.proto`), но отдельных декодеров под них нет.
- **Нерасшифрованные потоки**: пакеты типов 35 и 39 (самые массовые), пакеты 32 на
  самих танках (вероятно, повреждения модулей), часть методов. Список с числом в
  `battle.json → diagnostics.undecoded` и в конце `summary.md`.
- **Известная недоработка**: в `damage.reconcile_merged_damage` значение
  `missing_hits` считается как «попадания из результатов минус `state.hits`», но
  `state.hits` заполняется позже, в `compute_stats`, и на этом шаге равен нулю. Из-за
  этого условие `missing_hits > 0` почти всегда истинно и не отсекает лишних кандидатов.
  Поведение сохранено как в исходном коде, чтобы не менять результаты; на тестовых
  реплеях сверка урона всё равно сходится. Исправление: считать попадания до этого шага.
- Протестировано на 5 реплеях одной версии клиента.
