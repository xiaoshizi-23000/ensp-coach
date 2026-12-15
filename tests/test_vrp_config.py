import unittest

from vrp_config import build_expected, compare_config, parse_config


class ConfigDiffTests(unittest.TestCase):
    def check(self, apply, actual):
        return compare_config(build_expected(apply), parse_config(actual))

    def test_bgp_vpn_import_is_scoped_to_as_and_instance(self):
        config = """bgp 65000
 peer 10.255.0.3 as-number 65000
 #
 ipv4-family vpnv4
  peer 10.255.0.3 enable
 #
 ipv4-family vpn-instance BLUE
  import-route static
#
ospf 1
 import-route static
"""
        commands = ["bgp 65000", "ipv4-family vpn-instance BLUE", "import-route static"]
        self.assertEqual(self.check(commands, config)["hit"], 1)
        for wrong in (config.replace("BLUE", "RED"), config.replace("bgp 65000", "bgp 65100"),
                      config.replace("ipv4-family vpn-instance BLUE", "ipv4-family unicast")):
            self.assertEqual(self.check(commands, wrong)["hit"], 0)

    def test_bgp_natural_network_mask_only_matches_the_right_prefix(self):
        config = "bgp 65101\n ipv4-family unicast\n  network 192.168.30.0\n#"
        for mask in ("24", "255.255.255.0", "25"):
            plan = ["bgp 65101", "ipv4-family unicast", "network 192.168.30.0 " + mask]
            self.assertEqual(self.check(plan, config)["hit"], int(mask != "25"))
        self.assertEqual(self.check(["ospf 1", "area 0", "network 192.168.30.0 0.0.0.255"],
                                    "ospf 1\n area 0\n  network 192.168.30.0")["hit"], 0)

    def test_ospf_area_uses_nested_view(self):
        result = self.check(
            ["system-view", "ospf 1", "area 0", "network 10.0.12.0 0.0.0.255", "quit", "quit"],
            """#
ospf 1 router-id 1.1.1.1
 area 0.0.0.1
  network 10.0.12.0 0.0.0.255
#
return
""",
        )
        self.assertEqual(result["hit"], 0)
        self.assertTrue(any("network 10.0.12.0" in item for item in result["missing"]))

    def test_ospf_dotted_area_is_equivalent(self):
        result = self.check(
            ["ospf 1", "area 0", "network 10.0.12.0 0.0.0.255"],
            """#
ospf 1 router-id 1.1.1.1
 area 0.0.0.0
  network 10.0.12.0 0.0.0.255
#
return
""",
        )
        self.assertEqual(result["missing"], [])

    def test_command_on_another_interface_does_not_match(self):
        result = self.check(
            ["interface GigabitEthernet0/0/1", "ip address 192.0.2.1 24"],
            """#
interface GigabitEthernet0/0/2
 ip address 192.0.2.1 255.255.255.0
#
return
""",
        )
        self.assertTrue(any("ip address 192.0.2.1 24" in item for item in result["missing"]))

    def test_interface_abbreviation_and_mask_are_normalized(self):
        result = self.check(
            ["interface GE0/0/1", "ip address 192.0.2.1 255.255.255.0"],
            """#
interface GigabitEthernet0/0/1
 ip address 192.0.2.1 24
#
return
""",
        )
        self.assertEqual(result["missing"], [])

    def test_undo_shutdown_fails_when_interface_is_still_shutdown(self):
        result = self.check(
            ["interface GigabitEthernet0/0/1", "undo shutdown"],
            """#
interface GigabitEthernet0/0/1
 shutdown
#
return
""",
        )
        self.assertTrue(any("仍存在 shutdown" in item for item in result["missing"]))

    def test_undo_shutdown_passes_when_default_is_restored(self):
        result = self.check(
            ["interface GigabitEthernet0/0/1", "undo shutdown"],
            """#
interface GigabitEthernet0/0/1
 ip address 192.0.2.1 24
#
return
""",
        )
        self.assertEqual(result["missing"], [])

    def test_undo_area_detects_remaining_wrong_area(self):
        result = self.check(
            ["system-view", "ospf 1", "undo area 1", "area 0"],
            """#
ospf 1 router-id 1.1.1.1
 area 0.0.0.1
  network 10.0.12.0 0.0.0.255
#
return
""",
        )
        self.assertTrue(any("仍存在 area 1" in item for item in result["missing"]))

    def test_positive_command_after_undo_is_the_final_state(self):
        result = self.check(
            ["interface GigabitEthernet0/0/1", "undo ip address",
             "ip address 192.0.2.1 24"],
            """#
interface GigabitEthernet0/0/1
 ip address 192.0.2.1 255.255.255.0
#
return
""",
        )
        self.assertEqual(result["missing"], [])

    def test_vlan_batch_equivalence(self):
        result = self.check(
            ["vlan batch 10 20"],
            """#
vlan batch 10 20
#
return
""",
        )
        self.assertEqual(result["missing"], [])

    def test_extra_interface_command_is_reported(self):
        result = self.check(
            ["interface GigabitEthernet0/0/1", "port default vlan 10"],
            """#
interface GigabitEthernet0/0/1
 port default vlan 20
#
return
""",
        )
        self.assertTrue(any("port default vlan 20" in item for item in result["extra"]))

    def test_bgp_family_scope(self):
        result = self.check(
            ["bgp 100", "ipv4-family unicast", "network 192.0.2.0 255.255.255.0"],
            """#
bgp 100
 router-id 1.1.1.1
 ipv4-family unicast
  network 198.51.100.0 255.255.255.0
#
return
""",
        )
        self.assertTrue(any("192.0.2.0" in item for item in result["missing"]))


if __name__ == "__main__":
    unittest.main()
