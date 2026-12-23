import importlib.util
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "import_replay.py"
spec = importlib.util.spec_from_file_location("import_replay", MODULE_PATH)
replay_importer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay_importer)


def varint(value):
    out = bytearray()
    while value > 0x7F:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def p_int(field, value):
    return varint(field << 3) + varint(value)


def p_bytes(field, value):
    return varint((field << 3) | 2) + varint(len(value)) + value


def packet(packet_type, clock, payload):
    return struct.pack("<IIf", len(payload), packet_type, clock) + payload


def make_arena_method(event_type, oneof_field, message):
    wrapper = p_bytes(oneof_field, message)
    if len(wrapper) < 255:
        body = bytes([event_type, len(wrapper)]) + wrapper
    else:
        body = bytes([event_type, 0xFF]) + len(wrapper).to_bytes(3, "little") + wrapper
    return struct.pack("<IIi", 0, 55, len(body)) + body


def make_roster_event(entity_id=1001, nickname="AgentTest", team=1):
    entry = p_int(1, entity_id) + p_bytes(3, nickname.encode()) + p_int(4, team)
    list_message = p_bytes(1, entry)
    return make_arena_method(1, 1, list_message)


def make_results_pickle(entity_id=1001, account_id=999, nickname="AgentTest"):
    player = p_bytes(1, nickname.encode()) + p_int(3, 1)
    player_envelope = p_int(1, account_id) + p_bytes(2, player)
    vehicle = b"".join([
        p_int(1, 1000), p_int(2, 123), p_int(3, 145), p_int(4, 8),
        p_int(5, 6), p_int(8, 1777), p_int(11, 500), p_int(23, 735),
        p_int(101, account_id), p_int(102, 1), p_int(103, 250),
    ])
    vehicle_envelope = p_int(1, entity_id) + p_bytes(2, vehicle)
    protobuf = p_int(3, 1) + p_int(4, 1) + p_bytes(201, player_envelope) + p_bytes(301, vehicle_envelope)
    return b"\x80\x02\x8a\x01{" + b"T" + struct.pack("<i", len(protobuf)) + protobuf


class ReplayImporterTests(unittest.TestCase):
    def test_header_and_packets(self):
        data = struct.pack("<IQ", replay_importer.MAGIC, 0)
        data += bytes([3]) + b"abc" + bytes([4]) + b"test" + bytes([0])
        packet_bytes = packet(10, 1.25, b"xyz")
        header = replay_importer.parse_header(data + packet_bytes)
        self.assertEqual(header["client_hash"], "abc")
        self.assertEqual(header["client_version"], "test")
        parsed = list(replay_importer.iter_packets(data + packet_bytes, header["packet_start"]))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0][1], 10)
        self.assertAlmostEqual(parsed[0][2], 1.25)

    def test_protobuf_reader(self):
        payload = p_int(1, 123) + p_bytes(2, b"hello")
        fields = replay_importer.proto_fields(payload)
        self.assertEqual(replay_importer.first(fields, 1, 0), 123)
        self.assertEqual(replay_importer.first(fields, 2, 2), b"hello")

    def test_convert_small_replay(self):
        header = struct.pack("<IQ", replay_importer.MAGIC, 0)
        version = b"26.12.1_ruby"
        header += bytes([1]) + b"h" + bytes([len(version)]) + version + bytes([0])
        spawn = struct.pack("<IH8x3f", 1001, 2, 12.0, 3.0, -4.0)
        movement = struct.pack("<I8x9fB", 1001, 12.0, 3.0, -4.0, 0, 0, 0, 0.5, 0, 0, 0)
        vehicle_method_6 = struct.pack("<IIi", 1001, 6, 18) + bytes([1, 0]) + bytes(16)
        def shot_method(shooter, projectile):
            body = struct.pack("<IIB8f4s", shooter, projectile, 0,
                               12.0, 3.0, -4.0, 0.0, 0.0, 1.0, 9.8, 50.0, bytes(4))
            return struct.pack("<IIi", 0, 35, len(body)) + body
        replay_data = (header + packet(5, 0.0, spawn) + packet(8, 0.0, make_roster_event())
                       + packet(10, 0.1, movement) + packet(8, 0.2, vehicle_method_6)
                       + packet(8, 0.3, shot_method(1001, 7001))
                       + packet(8, 0.4, shot_method(9999, 7002)))
        meta = {
            "version": "26.12.1_ruby", "playerName": "AgentTest", "playerVehicleName": "Tank",
            "mapName": "test_map", "battleDuration": 1.0, "arenaUniqueId": "123", "dbid": "secret",
        }
        with tempfile.TemporaryDirectory() as tmp:
            archive_path = Path(tmp) / "sample.tbreplay"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("meta.json", json.dumps(meta))
                archive.writestr("data.replay", replay_data)
                archive.writestr("battle_results.dat", make_results_pickle())
            result = replay_importer.convert_replay(archive_path)
        self.assertEqual(result["schema"], "tank-agent-lab.replay.v2")
        self.assertEqual(len(result["vehicles"]), 1)
        self.assertEqual(result["vehicles"][0]["nickname"], "AgentTest")
        self.assertTrue(result["vehicles"][0]["is_recorder"])
        self.assertEqual(result["diagnostics"]["movement_frames"], 1)
        self.assertEqual(result["diagnostics"]["decoded_event_counts"].get("battle_end", 0), 0)
        self.assertEqual(result["diagnostics"]["method_counts"]["6"], 1)
        self.assertEqual(result["diagnostics"]["method_counts"]["35"], 2)
        self.assertEqual(result["diagnostics"]["decoded_event_counts"]["shot"], 2)
        # Only the shot attributed to a known tank is placed in the playback timeline.
        self.assertEqual([e["shooter"] for e in result["events"] if e["type"] == "shot"], [1001])
        self.assertNotIn("dbid", json.dumps(result))
        self.assertEqual(len(result["tracks"]["1001"]), 1)
        self.assertTrue(result["meta"]["results_available"])
        self.assertTrue(result["decoder"]["client_version_verified"])
        self.assertEqual(result["results"]["vehicles"][0]["stats"]["xp"], 145)
        self.assertEqual(result["results"]["vehicles"][0]["stats"]["mileage_m"], 735)

    def test_current_arena_oneof_and_base_flags(self):
        message = p_int(1, 2) + p_int(4, 75) + p_int(5, 1) + p_int(6, 1) + p_int(8, 2)
        decoded = replay_importer.decode_arena(bytes([12, len(p_bytes(11, message))]) + p_bytes(11, message))
        self.assertEqual(decoded["kind"], "strategic_point_status")
        self.assertEqual(decoded["payload_field"], 11)
        self.assertEqual(decoded["values"]["base"], 2)
        self.assertTrue(decoded["values"]["capture_stopped"])
        self.assertTrue(decoded["values"]["player_on_point"])

    def test_reload_event_decoding(self):
        update = p_int(1, 1001) + p_int(2, 2) + varint(3 << 3 | 5) + struct.pack("<f", 1.25) + p_int(4, 3)
        message = p_bytes(1, update)
        wrapper = p_bytes(14, message)
        payload = bytes([15, len(wrapper)]) + wrapper
        decoded = replay_importer.decode_arena(payload)
        self.assertEqual(decoded["kind"], "reload_time")
        self.assertEqual(decoded["values"]["updates"][0]["vehicle"], 1001)
        self.assertAlmostEqual(decoded["values"]["updates"][0]["time_left"], 1.25)
        self.assertEqual(decoded["values"]["updates"][0]["clip_size_left"], 3)


    def test_importer_warns_on_unverified_client_version(self):
        header = struct.pack("<IQ", replay_importer.MAGIC, 0)
        version = b"26.13.0_ruby"
        header += bytes([1]) + b"h" + bytes([len(version)]) + version + bytes([0])
        spawn = struct.pack("<IH8x3f", 1001, 2, 0.0, 0.0, 0.0)
        movement = struct.pack("<I8x9fB", 1001, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        replay_data = header + packet(5, 0.0, spawn) + packet(10, 0.1, movement)
        meta = {"version": "26.13.0_ruby", "battleDuration": 1.0, "playerName": "Test"}
        with tempfile.TemporaryDirectory() as tmp:
            archive_path = Path(tmp) / "unverified.tbreplay"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("meta.json", json.dumps(meta))
                archive.writestr("data.replay", replay_data)
            result = replay_importer.convert_replay(archive_path)
        self.assertFalse(result["decoder"]["client_version_verified"])
        self.assertTrue(any("не отмечен проверенным" in warning for warning in result["diagnostics"]["warnings"]))

    def test_safe_results_field_names(self):
        decoded = replay_importer.decode_battle_results(make_results_pickle())
        stats = decoded["vehicles"][0]["stats"]
        self.assertEqual(stats["xp"], 145)
        self.assertEqual(stats["mileage_m"], 735)
        self.assertNotEqual(stats["xp"], stats["mileage_m"])


if __name__ == "__main__":
    unittest.main()
