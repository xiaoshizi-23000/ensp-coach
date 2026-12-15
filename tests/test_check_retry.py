import unittest

import app


class CheckRetryPolicyTests(unittest.TestCase):
    def test_ping_gets_bounded_retries(self):
        self.assertEqual(app.check_retry_policy({"cmd": "ping -c 3 192.0.2.1"}), (3, 3.0))

    def test_protocol_peer_waits_longer(self):
        for cmd in ("display ospf peer brief", "display bgp vpnv4 all peer", "display mpls ldp session"):
            with self.subTest(cmd=cmd):
                self.assertEqual(app.check_retry_policy({"cmd": cmd}), (4, 5.0))

    def test_static_display_has_no_retry(self):
        self.assertEqual(app.check_retry_policy(
            {"cmd": "display ip routing-table 192.0.2.0"}), (1, 3.0))

    def test_explicit_attempts_override_default(self):
        self.assertEqual(app.check_retry_policy(
            {"cmd": "ping -c 3 192.0.2.1", "attempts": 2, "retry_wait": 1}), (2, 1.0))

    def test_attempts_are_clamped(self):
        self.assertEqual(app.check_retry_policy(
            {"cmd": "display version", "attempts": 99, "retry_wait": 99}), (6, 15.0))

    def test_non_finite_retry_wait_falls_back(self):
        self.assertEqual(app.check_retry_policy(
            {"cmd": "display version", "retry_wait": float("nan")}), (1, 3.0))

    def test_numeric_expectation_does_not_match_a_larger_number(self):
        self.assertFalse(app._expected_in_output("100.00% packet loss", "0.00% packet loss"))
        self.assertTrue(app._expected_in_output("0.00% packet loss", "0.00% packet loss"))

    def test_command_echo_is_not_a_result(self):
        cmd = "display stp brief | include ROOT"
        check = {"expect_any": ["ROOT", "Root"]}
        self.assertFalse(app._check_expectations(cmd, f"<SW1>{cmd}\r\n<SW1>", check)[0])
        self.assertTrue(app._check_expectations(cmd, f"{cmd}\r\nGE0/0/2 ROOT\r\n<SW1>", check)[0])

    def test_table_spacing_does_not_join_adjacent_rows(self):
        self.assertTrue(app._expected_in_output("RIP version   : 2", "RIP version : 2"))
        self.assertFalse(app._expected_in_output("AP1  0\r\n 1", "AP1 0 1"))

    def test_wrong_best_path_does_not_borrow_backup_next_hop(self):
        check = {"expect": ["*>", "203.0.113.10/32", "10.1.12.1"], "same_line": True}
        cmd = "display bgp routing-table"
        wrong = "*> 203.0.113.10/32   10.1.23.2\r\n*                   10.1.12.1"
        ok, reason = app._check_expectations(cmd, wrong, check)
        self.assertFalse(ok)
        self.assertIn("同一行", reason)
        self.assertTrue(app._check_expectations(cmd, "*> 203.0.113.10/32\t10.1.12.1", check)[0])

    def test_isolation_requires_positive_table_and_no_customer_route(self):
        cmd = "display ip routing-table"
        check = {"expect": ["Routing Tables: Public", "10.255.0.1/32 OSPF"], "absent": ["192.168.10.1/32"]}
        valid = "Routing Tables: Public\n 10.255.0.1/32    OSPF"
        self.assertTrue(app._check_expectations(cmd, valid, check)[0])
        for output in ("", cmd + "\r\n<P>", valid + "\nError: Incomplete command", "Routing Tables: Public",
                       valid + "\n192.168.10.1/32 Static"):
            with self.subTest(output=output):
                self.assertFalse(app._check_expectations(cmd, output, check)[0])

    def test_nat_source_and_translation_must_be_in_the_same_session(self):
        cmd = "display nat session all"
        check = {"expect": ["SrcAddr Vpn : 192.168.40.1", "DestAddr Vpn : 2.2.2.6", "New SrcAddr : 1.1.1.1"]}
        output = ("Protocol   : ICMP(1)\r\n  SrcAddr   Vpn : 192.168.40.1\r\n"
                  "  DestAddr  Vpn : 3.3.3.5\r\n  New SrcAddr : 1.1.1.1\r\n"
                  "  Protocol : ICMP(1)\r\n  SrcAddr   Vpn : 192.168.30.1\r\n"
                  "  DestAddr  Vpn : 2.2.2.6\r\n  New SrcAddr : 1.1.1.1\r\n<AR1>")
        self.assertFalse(app._check_expectations(cmd, output, check)[0])
        self.assertTrue(app._check_expectations(cmd, output.replace("3.3.3.5", "2.2.2.6"), check)[0])


if __name__ == "__main__":
    unittest.main()
