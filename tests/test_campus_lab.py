import copy
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

import app
import ensp_kit
import studio
from scripts.export_campus_lab import export_lab
from vrp_config import build_expected, compare_config, parse_config
from vrp_security import clean_command, clean_plan


LAB_PATH = Path(__file__).resolve().parents[1] / "labs" / "campus-comprehensive.json"


class CampusLabTests(unittest.TestCase):
    def setUp(self):
        self.lab = json.loads(LAB_PATH.read_text(encoding="utf-8"))

    def test_all_models_and_ports_generate_valid_native_xml(self):
        devices, links, errors = studio.validate_topology(self.lab["devices"], self.lab["links"])
        self.assertEqual(errors, [])
        xml, generated = ensp_kit.build_topo(dict(self.lab, devices=devices, links=links), 2200)
        root = ET.fromstring(xml.split("\n", 1)[1])
        native = {device.get("name"): device for device in root.findall("./devices/dev")}
        self.assertEqual(len(native), 18)
        self.assertEqual(len(root.findall("./lines/line/interfacePair")), 16)
        self.assertEqual(native["AP1"].get("system_mac"), "00-E0-FC-40-00-01")
        self.assertIn("-apMac 00-E0-FC-40-00-01", native["AP1"].get("settings"))
        self.assertIn("-apSN 21023544831000400001", native["AP1"].get("settings"))
        self.assertIn("-simsta_mac 54-89-98-40-00-12", native["Cellphone1"].get("settings"))
        self.assertIn("-ipaddr 2.2.2.6", native["Server1"].get("settings"))
        ports = [device["com_port"] for device in generated if device["com_port"]]
        self.assertEqual(ports, list(range(2200, 2210)))
        for name in ("STA1", "Cellphone1", "Server1"):
            self.assertEqual(native[name].get("com_port"), "0")

        ids = {device["id"]: device["name"] for device in generated}
        ac_link = next(line for line in root.findall("./lines/line")
                       if ids[line.get("destDeviceID")] == "AC1")
        self.assertEqual(ac_link.find("interfacePair").get("tarIndex"), "0")
        ap_link = next(line for line in root.findall("./lines/line")
                       if ids[line.get("destDeviceID")] == "AP1")
        self.assertEqual(ap_link.find("interfacePair").get("tarIndex"), "0")

    def test_console_only_plans_and_checks_pass_command_policy(self):
        models = {device["name"]: device["model"] for device in self.lab["devices"]}
        for step in self.lab["steps"]:
            self.assertTrue(step["check"])
            for name, commands in clean_plan(step["apply"]).items():
                self.assertTrue(ensp_kit.MODELS[models[name]]["console"])
                self.assertTrue(commands)
            for check in step["check"]:
                clean_command(check["cmd"], read_only=True)
                self.assertTrue(ensp_kit.MODELS[models[check["dev"]]]["console"])

    def test_import_preserves_ap_identity_and_snapshot_binding(self):
        configs = {device["name"]: {"model": device["model"], "config": "#\nsysname " + device["name"] + "\n#\nreturn"}
                   for device in self.lab["devices"] if ensp_kit.MODELS[device["model"]]["console"]}
        with tempfile.TemporaryDirectory() as folder:
            snapshot = studio.save_snapshot(folder, self.lab, configs)
            imported, snapshots = studio.read_import_package(studio.zip_bytes(self.lab, [snapshot]))
        ap = next(device for device in imported["devices"] if device["name"] == "AP1")
        self.assertEqual(ap["mac"], "00-E0-FC-40-00-01")
        self.assertEqual(ap["serial"], "21023544831000400001")
        self.assertFalse(imported["sandbox"])
        self.assertEqual(imported["mode"], "")
        self.assertEqual(imported["txttips"], self.lab["txttips"])
        self.assertEqual(studio.build_sandbox_lab(imported)["txttips"], self.lab["txttips"])
        self.assertEqual([s["check"] for s in imported["steps"]], [s["check"] for s in self.lab["steps"]])
        self.assertEqual(studio.topology_hash(imported), studio.topology_hash(self.lab))
        self.assertEqual(set(snapshots[0]["devices"]), set(configs))
        changed = copy.deepcopy(imported)
        next(device for device in changed["devices"] if device["name"] == "AP1")["mac"] = "00-E0-FC-40-00-02"
        with self.assertRaisesRegex(ValueError, "拓扑"):
            studio.validate_snapshot(snapshots[0], changed)

    def test_new_models_reject_invalid_ports_and_wireless_cables(self):
        for model, port in (("AC6005", "GE0/0/0"), ("AP6050", "GE0/0/2"),
                            ("Server", "Ethernet0/0/1"), ("STA", "GE0/0/0"),
                            ("Cellphone", "Ethernet0/0/0"), ("PC", "GE0/0/9")):
            with self.subTest(model=model, port=port), self.assertRaises(ValueError):
                ensp_kit.port_index(model, port)
        _, _, errors = studio.validate_topology(
            self.lab["devices"], self.lab["links"] + [{"a": "STA1", "b": "AP1"}])
        self.assertTrue(any("STA1" in error for error in errors))
        self.assertEqual(ensp_kit.port_index("PC", "Ethernet0/0/1"), 0)
        self.assertEqual(ensp_kit.port_index("PC", "GE0/0/0"), 0)

    def test_quoted_annotations_and_settings_remain_xml_attributes(self):
        lab = {"devices": [{"name": 'AP"1', "model": "AP6050", "serial": 'a"&<b'}],
               "links": [], "txttips": [{"text": 'SSID "mywifi" & <lab>'}]}
        xml, _ = ensp_kit.build_topo(lab)
        root = ET.fromstring(xml.split("\n", 1)[1])
        self.assertEqual(root.find("./devices/dev").get("name"), 'AP"1')
        self.assertIn('a"&<b', root.find("./devices/dev").get("settings"))
        self.assertEqual(root.find("./txttips/txttip").get("content"), 'SSID "mywifi" & <lab>')

    def test_snapshot_capture_includes_ac_ap_and_skips_gui_endpoints(self):
        _, generated = ensp_kit.build_topo(self.lab)
        ports = {device["name"]: device["com_port"] for device in generated}
        with mock.patch.object(app, "read_state", return_value={"ports": ports}), \
                mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "console", return_value=[("display current-configuration", "sysname test")]) as console, \
                mock.patch.object(studio, "save_snapshot", return_value={"id": "snap-test", "label": "test", "at": 1, "devices": {}, "topologyHash": "hash"}) as save:
            result = app.capture_lab_snapshot(self.lab)
        self.assertTrue(result["ok"])
        self.assertEqual(console.call_count, 10)
        configs = save.call_args.args[2]
        self.assertIn("AC1", configs)
        self.assertIn("AP1", configs)
        self.assertNotIn("STA1", configs)
        self.assertNotIn("Cellphone1", configs)
        self.assertNotIn("Server1", configs)

    def test_native_package_uses_the_saved_ids_ports_and_only_their_startup_files(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            path = base / "saved.topo"
            xml, devices = ensp_kit.build_topo(self.lab, 2600)
            path.write_text(xml, encoding="gb18030")
            for dev in devices:
                subdir = base / dev["id"]
                subdir.mkdir()
                (subdir / "unrelated.txt").write_text("not part of the project")
                if dev["model"] == "Server":
                    (subdir / "PC.xml").write_text(
                        "<PC><ipaddr>2.2.2.6</ipaddr><ipmask>255.255.255.0</ipmask>"
                        "<gateway>2.2.2.1</gateway></PC>", encoding="utf-16")
                elif dev["com_port"] and dev["model"] != "AP6050":
                    file = subdir / ("flash.efz" if dev["model"] == "S5700" else "vrpcfg.zip")
                    with zipfile.ZipFile(file, "w") as startup:
                        startup.writestr("vrpcfg.cfg", "#\nsysname " + dev["name"] + "\n#\nreturn")
            output = base / "out"
            manifest = export_lab(output, saved_topo=path)
            self.assertEqual(manifest["console_ports"]["R1"], 2000)
            with zipfile.ZipFile(output / "campus-comprehensive-configured.zip") as archive:
                root = ET.fromstring(archive.read("campus-comprehensive.topo").decode("gb18030").split("\n", 1)[1])
                self.assertEqual({d.get("id") for d in root.findall("./devices/dev")}, {d["id"] for d in devices})
                self.assertEqual(json.loads(archive.read("manifest.json"))["console_ports"]["R1"], 2600)
                self.assertFalse(any(f.endswith("unrelated.txt") for f in archive.namelist()))
                startup_files = [f for f in archive.namelist() if f.endswith(("flash.efz", "vrpcfg.zip", "PC.xml"))]
                self.assertEqual(len(startup_files), 10)
                for file in startup_files:
                    self.assertEqual(archive.read(file), (base / file).read_bytes())
            (base / devices[0]["id"] / "vrpcfg.zip").unlink()
            with self.assertRaisesRegex(ValueError, "R1"):
                export_lab(output, saved_topo=path)

    def test_save_skips_fit_ap_and_finishes_switch_filename_prompt(self):
        state = {"devices": self.lab["devices"], "ports": {"AP1": 2009, "SW1": 2003, "STA1": 0}}
        client = mock.Mock()
        client.cmd.side_effect = ["<SW1>", "Continue?[Y/N]", "Please input the file name [vrpcfg.zip]:",
                                  "Save the configuration successfully.\n<SW1>"]
        with mock.patch.object(app, "read_state", return_value=state), \
                mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "Vrp", return_value=client) as vrp:
            result = app.save_all(self.lab)
        self.assertTrue(result["ok"])
        self.assertEqual([row["dev"] for row in result["report"]], ["SW1"])
        vrp.assert_called_once_with("127.0.0.1", 2003, timeout=20)
        self.assertEqual([call.args[0] for call in client.cmd.call_args_list], ["return", "save", "y", ""])

    def test_diff_uses_operational_defaults_only_when_confirmed(self):
        expected = build_expected(["system-view", "wlan", "security-profile name wlan", "security open",
                                   "quit", "regulatory-domain-profile name wlan", "country-code CN", "return"])
        values = {"display current-configuration": "wlan\n security-profile name wlan\n regulatory-domain-profile name wlan",
                  "display security-profile name wlan": "Security policy     : Open system",
                  "display regulatory-domain-profile name wlan": "Country code     : CN"}
        with mock.patch.object(app, "console", side_effect=lambda p, cmds, t: [(c, values[c]) for c in cmds]):
            self.assertFalse(compare_config(expected, app._read_step_config(2008, expected))["missing"])
            values["display security-profile name wlan"] = "Security policy : WPA2"
            values["display regulatory-domain-profile name wlan"] = "Country code : US"
            self.assertEqual(len(compare_config(expected, app._read_step_config(2008, expected))["missing"]), 2)

    def test_step_diff_allows_another_steps_nat_only_on_the_intended_port(self):
        state = {"ports": {"AR1": 2001}}
        output = ("interface GigabitEthernet0/0/0\n nat outbound 2000\n#\n"
                  "interface GigabitEthernet0/0/1\n nat outbound 2000\n#")
        with mock.patch.object(app, "read_state", return_value=state), \
                mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "console", return_value=[("display current-configuration", output)]):
            result = app.diff_step(self.lab, self.lab["steps"][3])
        ar = next(rep for rep in result["reports"] if rep["dev"] == "AR1")
        self.assertEqual(ar["extra"], ["interface ge0/0/1 → nat outbound 2000"])
        self.assertTrue(any("ip address 1.1.1.1" in entry for entry in ar["missing"]))


class WlanCommandTests(unittest.TestCase):
    def test_empty_wlan_profile_views_close_before_the_next_profile(self):
        commands = studio.config_commands("wlan\n security-profile name wlan\n ssid-profile name wlan\n  ssid mywifi\n#")
        self.assertEqual(commands[1:5], ["security-profile name wlan", "quit", "ssid-profile name wlan", "ssid mywifi"])

    def test_known_ap_group_confirmation_is_completed_before_next_command(self):
        client = mock.Mock()
        client.cmd.side_effect = ["Warning: AP will reset. Continue? [Y/N]:", "[AC1-wlan-ap-0]"]
        output = app._config_command(client, "ap-group aps", 30)
        self.assertIn("[AC1-wlan-ap-0]", output)
        self.assertEqual(client.cmd.call_args_list, [mock.call("ap-group aps", 30), mock.call("y", 30)])

    def test_other_confirmations_are_declined_and_reported(self):
        client = mock.Mock()
        client.cmd.side_effect = ["Continue? [Y/N]:", "[AC1]"]
        with self.assertRaisesRegex(RuntimeError, "手动执行"):
            app._config_command(client, "save", 30)
        self.assertEqual(client.cmd.call_args_list[-1], mock.call("n", 30))

    def test_wlan_views_do_not_match_another_profile_or_radio(self):
        expected = build_expected([
            "system-view", "wlan", "ssid-profile name wlan", "ssid mywifi", "quit",
            "ap-group name aps", "radio 0", "vap-profile wlan wlan 1", "return",
        ])
        actual = parse_config("""#
wlan
 ssid-profile name other
  ssid mywifi
 ap-group name aps
  radio 1
   vap-profile wlan wlan 1
#
return
""")
        diff = compare_config(expected, actual)
        self.assertTrue(any("ssid mywifi" in missing for missing in diff["missing"]))
        self.assertTrue(any("vap-profile wlan wlan 1" in missing for missing in diff["missing"]))


if __name__ == "__main__":
    unittest.main()
