"""Идентификаторы пакетов, методов и свойств data.replay."""

GAME_ENTITY = 0x111DFEFD  # камера/служебная сущность из movement.csv
UNKNOWN_ENTITY = 0xFFFFFFFF

PACKET_ENTITY_CREATE = 5
PACKET_PROPERTY = 7
PACKET_ENTITY_METHOD = 8
PACKET_MOVEMENT = 10
PACKET_NESTED_PROPERTY = 32

METHOD_HEALTH = 2
METHOD_BATTLE_END = 6
METHOD_HIT = 9
METHOD_PROJECTILE_POINT = 25
METHOD_IMPACT = 33
METHOD_SHOT = 35
METHOD_ARENA_EVENT = 55

PROPERTY_VISIBILITY = 0
PROPERTY_TURRET_YAW = 2
PROPERTY_HEALTH = 3

ENTITY_TYPE_DESTRUCTIBLE_CHUNK = 3
CHUNK_SIZE = 100.0  # м

# Арена-события (метод 55 у Avatar). Тип события, имя и номер поля в oneof
# сообщения UpdateArena из клиента (UpdateArena.proto). Имена — как в схеме.
# Проверка актуальности: python -m blitz_schema check
ARENA_VEHICLE_LIST = 1
ARENA_PERIOD = 3
ARENA_STATISTICS = 4
ARENA_VEHICLE_STATISTICS = 5
ARENA_VEHICLE_KILLED = 6
ARENA_AVATAR_READY = 7
ARENA_STRATEGIC_POINT_STATUS = 12  # состояние базы/точки захвата
ARENA_WIN_POINTS = 13  # очки команды (режим «превосходство»)
ARENA_RELOAD_TIME = 15
ARENA_OBSERVED_STATUS = 16
ARENA_RELOAD_TIME_LIST = 17
ARENA_GAME_MODE_DATA = 18
ARENA_BATTLE_HINTS_INFO = 23
ARENA_BATTLE_CHAT_CONFIG = 25

# тип события -> (имя сообщения в схеме, номер поля в UpdateArena)
ARENA_EVENTS = {
    ARENA_VEHICLE_LIST: ("vehicle_list", 1),
    ARENA_PERIOD: ("period", 3),
    ARENA_STATISTICS: ("statistics", 4),
    ARENA_VEHICLE_STATISTICS: ("vehicle_statistics", 5),
    ARENA_VEHICLE_KILLED: ("vehicle_killed", 6),
    ARENA_AVATAR_READY: ("avatar_ready", 7),
    ARENA_STRATEGIC_POINT_STATUS: ("strategic_point_status", 11),
    ARENA_WIN_POINTS: ("win_points", 12),
    ARENA_RELOAD_TIME: ("reload_time", 14),
    ARENA_OBSERVED_STATUS: ("observed_status", 15),
    ARENA_RELOAD_TIME_LIST: ("reload_time_list", 16),
    ARENA_GAME_MODE_DATA: ("game_mode_data", 17),
    ARENA_BATTLE_HINTS_INFO: ("battle_hints_info", 20),
    ARENA_BATTLE_CHAT_CONFIG: ("battle_chat_config", 22),
}
