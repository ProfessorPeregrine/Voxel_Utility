import unittest
import zlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from voxel_wifi_utility import make_legacy_packet


class LegacyPacketTests(unittest.TestCase):
    def test_full_payload_frame(self):
        payload = bytes(range(256)) * 16  # 4096 bytes
        packet = make_legacy_packet(7, payload)
        self.assertEqual(len(packet), 4112)
        self.assertEqual(packet[:4], b'\x5a\x5a\xa5\xa5')
        self.assertEqual(int.from_bytes(packet[4:8], 'big'), 7)
        self.assertEqual(int.from_bytes(packet[8:12], 'big'), 4096)
        self.assertEqual(int.from_bytes(packet[12:16], 'big'), zlib.crc32(payload) & 0xffffffff)
        self.assertEqual(packet[16:], payload)

    def test_short_payload_zero_padded(self):
        payload = b'abc123'
        packet = make_legacy_packet(0, payload)
        self.assertEqual(len(packet), 4112)
        self.assertEqual(int.from_bytes(packet[8:12], 'big'), len(payload))
        self.assertEqual(int.from_bytes(packet[12:16], 'big'), zlib.crc32(payload) & 0xffffffff)
        self.assertEqual(packet[16:16 + len(payload)], payload)
        self.assertEqual(packet[16 + len(payload):], b'\x00' * (4096 - len(payload)))

    def test_rejects_empty_payload(self):
        with self.assertRaises(ValueError):
            make_legacy_packet(0, b'')

    def test_rejects_oversized_payload(self):
        with self.assertRaises(ValueError):
            make_legacy_packet(0, b'\x00' * 4097)


if __name__ == '__main__':
    unittest.main()
