import unittest
from unittest import mock

import ensp_kit
from ensp_kit import Vrp


class VrpLoginTests(unittest.TestCase):
    def test_relogs_after_console_idle_message(self):
        client = Vrp()
        client.s = mock.Mock()
        client.read = mock.Mock(side_effect=["Configuration console exit, please press any key to log on", "<R1>"])
        with mock.patch("ensp_kit.socket.create_connection", return_value=client.s):
            text = client.open()
        self.assertIn("<R1>", text)
        self.assertEqual(client.s.sendall.call_args_list, [mock.call(b"\r"), mock.call(b"\r")])

    def test_refuses_password_prompt(self):
        client = Vrp()
        client.s = mock.Mock()
        client.read = mock.Mock(return_value="Login authentication\r\n\r\nPassword:")
        with mock.patch("ensp_kit.socket.create_connection", return_value=client.s):
            with self.assertRaisesRegex(RuntimeError, "登录密码"):
                client.open()
        client.s.close.assert_called_once()


class FakeSocket:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.sent = []
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value

    def recv(self, size):
        if not self.chunks:
            raise ensp_kit.socket.timeout()
        item = self.chunks.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def sendall(self, data):
        self.sent.append(data)


class VrpReadTests(unittest.TestCase):
    def test_paginated_config_preserves_indent_after_split_cursor_erase(self):
        client = Vrp()
        client.s = FakeSocket([b"#\r\n  ---- Mo", b"re ----\x1b[42D" + b" " * 42,
                               b"\x1b[42Drip 1\r\n  ---- More ----", b"\x1b[42D" + b" " * 42,
                               b"\x1b[42D version 2\r\n<SW3>"])
        self.assertEqual(client.read(0.2), "#\r\nrip 1\r\n version 2\r\n<SW3>")
        self.assertEqual(client.s.sent, [b" ", b" "])

    def test_save_returns_at_switch_filename_prompt_even_with_a_log(self):
        client = Vrp()
        client.s = FakeSocket([b"y\r\nInfo: Please input the file name ( *.cfg, *.zip ) [vrp",
                               b"cfg.zip]:\r\nSW1 %%01CFM/4/SAVE(l)[1]:The user chose Y"])
        self.assertIn("[vrpcfg.zip]:", client.read(0.2))

    def test_config_version_in_separate_packet_is_not_a_system_prompt(self):
        client = Vrp()
        client.s = FakeSocket([b"display current-configuration\r\n[V200R003C00]",
                               b"\r\n#\r\ninterface GigabitEthernet0/0/1.100\r\n",
                               b" dot1q termination vid 100\r\n#\r\nreturn\r\n<R2>"])
        result = client.read(0.2)
        self.assertIn("dot1q termination vid 100", result)
        self.assertTrue(result.endswith("<R2>"))

    def test_read_completes_on_prompt(self):
        client = Vrp()
        client.s = FakeSocket([b"show something\r\n<R1>"])
        self.assertEqual(client.read(0.2), "show something\r\n<R1>")

    def test_read_raises_on_eof(self):
        client = Vrp()
        client.s = FakeSocket([b"partial ", b""])
        with self.assertRaises(ensp_kit.VrpClosed):
            client.read(0.2)

    def test_read_raises_on_timeout_without_prompt(self):
        client = Vrp()
        client.s = FakeSocket([b"partial output"])
        with self.assertRaises(ensp_kit.VrpTimeout):
            client.read(0.15)

    def test_drain_stops_on_idle(self):
        client = Vrp()
        client.s = FakeSocket([])
        client._drain()
        self.assertEqual(client.buf, "")

    def test_drain_refuses_closed_socket(self):
        client = Vrp()
        client.s = FakeSocket([b""])
        with self.assertRaises(ensp_kit.VrpClosed):
            client._drain()


if __name__ == "__main__":
    unittest.main()
