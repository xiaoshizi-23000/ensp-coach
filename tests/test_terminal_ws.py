import os
import socket
import struct
import unittest

import terminal_ws


def frame(opcode=1, payload=b"", fin=True, masked=True, rsv=0):
    first = (0x80 if fin else 0) | (rsv << 4) | opcode
    length = len(payload)
    mask_bit = 0x80 if masked else 0
    if length < 126:
        header = bytes((first, mask_bit | length))
    else:
        header = bytes((first, mask_bit | 126)) + struct.pack("!H", length)
    if not masked:
        return header + payload
    mask = b"\x01\x02\x03\x04"
    body = bytes(payload[i] ^ mask[i % 4] for i in range(length))
    return header + mask + body


class FrameTests(unittest.TestCase):
    def setUp(self):
        self.left, self.right = socket.socketpair()

    def tearDown(self):
        self.left.close()
        self.right.close()

    def test_reads_text_and_control_frames(self):
        self.left.sendall(frame(1, b"hello"))
        self.assertEqual(terminal_ws.recv_frame(self.right), (True, 1, b"hello"))
        self.left.sendall(frame(9, b"p"))
        self.assertEqual(terminal_ws.recv_frame(self.right), (True, 9, b"p"))

    def test_rejects_unmasked_and_reserved_bits(self):
        for raw in (frame(1, b"x", masked=False), frame(1, b"x", rsv=1)):
            self.left.sendall(raw)
            with self.assertRaises(terminal_ws.FrameError):
                terminal_ws.recv_frame(self.right)

    def test_rejects_fragmented_control_frame(self):
        self.left.sendall(frame(9, b"x", fin=False))
        with self.assertRaises(terminal_ws.FrameError):
            terminal_ws.recv_frame(self.right)

    def test_decode_message_rejects_bad_utf8_and_non_object(self):
        with self.assertRaises(terminal_ws.FrameError):
            terminal_ws._decode_message(1, b"\xff")
        self.assertIsNone(terminal_ws._decode_message(1, b"[]"))
        self.assertEqual(terminal_ws._decode_message(1, b'{"type":"ping"}'),
                         {"type": "ping"})


if __name__ == "__main__":
    unittest.main()
