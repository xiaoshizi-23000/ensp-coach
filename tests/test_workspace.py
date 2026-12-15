import copy
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

import ailab
import app
import ensp_kit
import studio


def router(n):
    return {"name": f"R{n}", "model": "AR2220"}


class DesignTests(unittest.TestCase):
    def test_all_builtin_wiring_is_valid_and_matches_native_layout(self):
        files = list(Path(app.LABS_DIR).glob("*.json"))
        self.assertTrue(files)
        for file in files:
            with self.subTest(lab=file.stem):
                lab = json.loads(file.read_text(encoding="utf-8"))
                original = copy.deepcopy(lab)
                report = studio.inspect_topology(lab["devices"], lab.get("links", []))
                self.assertEqual(report["errors"] + report["warnings"], [])
                view = app.public_lab(lab)
                self.assertEqual(lab, original)
                xml, generated = ensp_kit.build_topo(view)
                root = ElementTree.fromstring(xml.split("\n", 1)[1])
                self.assertEqual(len(root.findall("./lines/line/interfacePair")), len(view["links"]))
                self.assertEqual([(d["x"], d["y"]) for d in generated],
                                 [(d["x"], d["y"]) for d in view["devices"]])

    def test_reserve_explicit_ports_before_automatic_and_reject_aliases(self):
        devices = [router(1), router(2)]
        links = [{"a": "R1", "b": "R2"}, {"a": "R2", "b": "R1", "bPort": "GigabitEthernet0/0/0"}]
        result = studio.inspect_topology(devices, links)
        self.assertTrue(result["ok"])
        self.assertEqual(result["links"][0]["aPort"], "GE0/0/1")
        self.assertEqual(result["summary"]["spare_ports"], 2)
        links[0]["aPort"] = "GE0/0"
        self.assertIn("占用", studio.inspect_topology(devices, links)["errors"][0])
        links[0]["aPort"] = "Serial0/0/0"
        self.assertFalse(studio.inspect_topology(devices, links)["ok"])

    def test_ai_generation_rejects_impossible_wiring(self):
        lab = app.get_lab("vrrp-gateway")
        lab["links"].append({"a": "PC1", "b": "SW2", "aPort": "Ethernet0/0/1", "bPort": "GE0/0/1"})
        _, errors = ailab.validate(lab)
        self.assertTrue(any("占用" in issue and "PC1" in issue for issue in errors))

    def test_specialist_labs_keep_operational_checks_when_shared(self):
        labs = {item["id"] for item in app.list_labs()
                if item["level"] == "HCIE" and item["source"] == "builtin"}
        self.assertTrue({"bgp-rr", "hcie-bgp-policy", "mpls-ldp", "hcie-l3vpn"} <= labs)
        route = app.course_data("hcie")
        self.assertEqual(labs, {item["id"] for stage in route["stages"] for item in stage["labs"]
                                if item["level"] == "HCIE"})
        for lab_id in labs:
            with self.subTest(lab=lab_id):
                lab = app.get_lab(lab_id)
                shared, _ = studio.read_import_package(studio.zip_bytes(lab, []))
                self.assertEqual(shared["level"], "HCIE")
                self.assertEqual([s["check"] for s in shared["steps"]], [s["check"] for s in lab["steps"]])
                self.assertEqual([s["id"] for s in shared["steps"] if s.get("transient")],
                                 [s["id"] for s in lab["steps"] if s.get("transient")])
                self.assertEqual(ailab.validate(shared)[1], [])

    def test_ai_and_import_reject_ambiguous_or_empty_expectations(self):
        for fields in ({"expect": "Public", "absent": "BLUE"}, {"expect": "Public", "absent": [" "]},
                       {"expect": [" "], "absent": ["BLUE"]}, {"expect": "Public", "same_line": "false"},
                       {"expect_any": ["Public"], "absent": ["BLUE"]}, {"expect_any": ["up"], "same_line": True},
                       {"expect": "Public", "expect_any": ["up"]}):
            with self.subTest(fields=fields):
                lab = app.get_lab("bgp-rr")
                lab["steps"][0]["check"] = [dict(fields, dev="R1", cmd="display ip routing-table")]
                with self.assertRaises(ValueError):
                    studio.sanitize_import_lab(lab)
                self.assertTrue(ailab.validate(lab)[1])

    def test_expert_generation_preserves_checks_but_requires_own_trial(self):
        lab = app.get_lab("hcie-l3vpn")
        lab["level"] = "进阶"
        response = {"ok": True, "content": json.dumps(lab, ensure_ascii=False)}
        with mock.patch.object(ailab.ai, "ready", return_value=True), \
                mock.patch.object(ailab.ai, "cloud_allowed", return_value=True), \
                mock.patch.object(ailab.ai, "load_config", return_value={}), \
                mock.patch.object(ailab.ai, "chat", return_value=response) as chat:
            generated = ailab.generate("hcie-datacom 骨干专线")["lab"]
            self.assertIn("same_line", chat.call_args.args[0][0]["content"])
            self.assertEqual(generated["level"], "HCIE")
            self.assertNotIn("verified", generated)
            self.assertEqual(generated["steps"][-1]["check"], lab["steps"][-1]["check"])
            ordinary = ailab.generate("跨站点专线")["lab"]
            self.assertEqual(ordinary["level"], "进阶")

    def test_chat_context_allows_two_hint_steps(self):
        with mock.patch.object(app, "read_state", return_value=None):
            messages, lab, step, _ = app._chat_messages({"lab_id": "hcie-l3vpn", "step_id": "s7"})
        self.assertEqual(len(step["hints"]), 2)
        self.assertIn(lab["title"], messages[0]["content"])
        self.assertIn("ipv4-family vpnv4", messages[0]["content"])

    def test_endpoint_advice_excludes_wireless_devices_and_allows_saving(self):
        pc = dict(name="PC1", model="PC", ip="192.168.0.10", mask="255.255.255.0", gateway="192.168.0.1")
        devices = [pc, dict(pc, name="PC2", gateway="192.168.1.1"), router(1),
                   {"name": "STA1", "model": "STA"}, {"name": "Phone", "model": "Cellphone"}]
        links = [{"a": "PC1", "b": "R1"}]
        report = studio.inspect_topology(devices, links)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["components"], 2)
        self.assertCountEqual([r["code"] for r in report["warnings"]], [
            "duplicate-address", "gateway-outside-subnet", "unconnected-endpoint", "disconnected-topology"])
        self.assertTrue(studio.build_sandbox_lab(dict(title="地址练习", devices=devices, links=links))["sandbox"])
        links.append({"a": "R1", "b": "STA1"})
        self.assertFalse(studio.inspect_topology(devices, links)["ok"])

    def test_layout_handles_chains_fanout_islands_and_partial_coordinates(self):
        devices = [router(i) for i in range(32)]
        for links in ([], [{"a": f"R{i}", "b": f"R{i+1}"} for i in range(31)],
                      [{"a": "R0", "b": f"R{i}"} for i in range(1, 24)]):
            arranged = copy.deepcopy(devices)
            ensp_kit.layout(arranged, links, arrange=True)
            for i, device in enumerate(arranged):
                self.assertTrue(0 <= device["x"] <= 3000 and 0 <= device["y"] <= 3000)
                for other in arranged[i + 1:]:
                    self.assertTrue(abs(other["x"] - device["x"]) >= 116 or abs(other["y"] - device["y"]) >= 68)
            before = copy.deepcopy(arranged)
            ensp_kit.layout(arranged, links, arrange=True)
            self.assertEqual(before, arranged)
        partial = [router(1), dict(router(2), x=100, y=85)]
        ensp_kit.layout(partial, [])
        self.assertEqual(partial[1], dict(router(2), x=100, y=85))
        self.assertNotEqual((partial[0]["x"], partial[0]["y"]), (100, 85))

    def test_step_focus_omits_fault_locations(self):
        lab = {"devices": [router(1), router(2)], "links": [], "inject": {"R1": ["shutdown"]},
               "steps": [{"apply": {"R1": []}, "check": [{"dev": "R2"}], "hints": ["hint"]}]}
        self.assertEqual(app.public_lab(lab)["steps"][0]["focusDevices"], ["R1", "R2"])
        view = app.public_lab(dict(lab, mode="troubleshoot"))
        self.assertEqual(view["steps"][0]["focusDevices"], [])
        self.assertNotIn("inject", view)
        self.assertFalse({"apply", "check", "hints"}.intersection(view["steps"][0]))

    def test_interface_sample_uses_physical_rows_and_leaves_unknowns_unset(self):
        table = """Interface PHY Protocol InUti OutUti
        GigabitEthernet0/0/1 up up 0% 0%
        GE0/0/2 *down down 0% 0%
        GE0/0/3 up down(b) 0% 0%
        GigabitEthernet0/0/1.10 down down 0% 0%
        GE0/0/42 up up 0% 0%
        Vlanif10 up up 0% 0%"""
        result = studio.interface_sample("S5700", table)
        self.assertEqual(len(result), 3)
        self.assertEqual(result["GE0/0/1"], {"phy": "up", "protocol": "up"})
        self.assertEqual(result["GE0/0/2"]["phy"], "*down")
        self.assertEqual(result["GE0/0/3"]["protocol"], "down")
        self.assertEqual(studio.interface_sample("S5700", "Error: Unrecognized command"), {})

    def test_spanning_tree_sample_maps_only_cist_physical_roles(self):
        output = """MSTID  Port                        Role  STP State
  0    GigabitEthernet0/0/1        ROOT  FORWARDING
  0    GigabitEthernet0/0/2        ALTE  DISCARDING
  0    GigabitEthernet0/0/3        DESI  FORWARDING
  1    GigabitEthernet0/0/4        ROOT  FORWARDING
  0    GigabitEthernet0/0/5        ROOT  LEARNING
"""
        self.assertEqual(studio.spanning_tree_sample("S5700", output), {
            "GE0/0/1": {"role": "ROOT", "stp": "FORWARDING"},
            "GE0/0/2": {"role": "ALTE", "stp": "DISCARDING"},
            "GE0/0/3": {"role": "DESI", "stp": "FORWARDING"},
            "GE0/0/5": {"role": "ROOT", "stp": "LEARNING"},
        })

    def test_rstp_lab_enables_protocol_and_checks_observed_port_roles(self):
        lab = app.get_lab("rstp")
        mode, _, priorities, root, root_ports, nonroot, state = lab["steps"][2:]
        self.assertTrue(all("stp enable" in mode["apply"][name] and
                            "stp mode rstp" in mode["apply"][name] for name in ("SW1", "SW2", "SW3")))
        self.assertEqual(priorities["apply"]["SW2"][1], "stp root primary")
        self.assertEqual(priorities["apply"]["SW1"][1], "stp priority 4096")
        self.assertEqual(priorities["apply"]["SW3"][1], "stp priority 8192")
        checks = {(item["dev"], item["cmd"]): item
                  for step in (root_ports, nonroot, state) for item in step["check"]}
        self.assertEqual(checks[("SW2", "display stp brief | include 0/0/1[ ]")]["expect"],
                         ["DESI", "FORWARDING"])
        self.assertEqual(checks[("SW1", "display stp brief | include 0/0/2[ ]")]["expect"],
                         ["DESI", "FORWARDING"])
        self.assertEqual(checks[("SW3", "display stp brief | include 0/0/2[ ]")]["expect"],
                         ["ALTE", "DISCARDING"])
        for step in lab["steps"]:
            for check in step["check"]:
                app.clean_command(check["cmd"], read_only=True)
        self.assertEqual(lab["steps"][3]["check"][0]["expect"],
                         ["CIST Root/ERPC :", " / "])

    def test_exact_rstp_interface_filter_does_not_confuse_port_ten(self):
        command = "display stp brief | include 0/0/1[ ]"
        expected = {"expect": ["ROOT", "FORWARDING"]}
        # With the exact trailing-space filter, a GE0/0/10 table row must not appear.
        line_10 = "MSTID Port Role STP State"
        line_1 = "MSTID Port Role STP State\n0 GigabitEthernet0/0/1 ROOT FORWARDING"
        self.assertFalse(app._check_expectations(command, line_10, expected)[0])
        self.assertTrue(app._check_expectations(command, line_1, expected)[0])


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, path in {"WORK_DIR": self.root, "GEN_DIR": self.root / "generated",
                           "HIST_DIR": self.root / "hist", "GRADES": self.root / "grades.json"}.items():
            patcher = mock.patch.object(app, name, str(path))
            patcher.start()
            self.addCleanup(patcher.stop)
        os.makedirs(app.GEN_DIR)

    def test_covered_start_button_does_not_click_another_window(self):
        user32 = mock.Mock()
        with mock.patch("ctypes.windll", create=True) as windll, \
                mock.patch.object(app, "_visible_ensp_window", return_value=(10, 0, 0, 900, 600)), \
                mock.patch.object(app, "_activate", return_value=True), \
                mock.patch.object(app, "_root_at", return_value=11), mock.patch.object(app.time, "sleep"):
            windll.user32 = user32

            def get_rect(hwnd, rect):
                rect._obj.right, rect._obj.bottom = 900, 600
                return True

            user32.GetWindowRect.side_effect = get_rect
            self.assertFalse(app._click_start((659, 56))["ok"])
            user32.mouse_event.assert_not_called()

    def test_invalid_build_leaves_previous_project_and_progress_in_place(self):
        lab = {"id": "old", "devices": [router(1)], "links": [{"a": "R1", "b": "R1"}]}
        files = [self.root / f"old.{suffix}" for suffix in ("state.json", "topo", "progress.json")]
        for f in files:
            f.write_bytes(b"existing data")
        with mock.patch.object(app, "probe") as check, self.assertRaisesRegex(ValueError, "接线"):
            app.build(lab)
        check.assert_not_called()
        self.assertTrue(all(f.read_bytes() == b"existing data" for f in files))

    def test_edit_title_or_position_preserves_build_rewiring_invalidates_it(self):
        payload = dict(title="我的拓扑", devices=[router(1), router(2)], links=[{"a": "R1", "b": "R2"}])
        lab = app.save_topology_lab(payload)["lab"]
        state = {"ports": {"R1": 2000}, "devices": [{"name": "R1", "port": 2000}]}
        app.write_json(app.state_path(lab["id"]), state)
        topo = self.root / (lab["id"] + ".topo")
        topo.write_bytes(b"saved")
        lab["devices"][0]["x"] += 10
        lab["title"] = "改过的标题"
        saved = app.save_topology_lab(lab)
        self.assertTrue(saved["mappingRetained"] and saved["sameTopology"])
        self.assertEqual(app.read_state(lab["id"]), state)
        self.assertEqual(topo.read_bytes(), b"saved")
        lab["links"][0]["bPort"] = "GE0/0/2"
        self.assertFalse(app.save_topology_lab(lab)["sameTopology"])
        self.assertIsNone(app.read_state(lab["id"]))
        self.assertFalse(topo.exists())

    def test_status_runs_distinct_console_checks_concurrently_in_device_order(self):
        gate = threading.Barrier(2, timeout=3)
        devices = [dict(name=f"D{i}", port=p) for i, p in enumerate([2011, 0, 2012, 2011, -1, True])]

        def check(port):
            gate.wait()
            return port == 2011

        with mock.patch.object(app, "read_state", return_value={"devices": devices}), \
                mock.patch.object(app, "probe", side_effect=check) as probe:
            report = app.status("sample")
        self.assertCountEqual(probe.call_args_list, [mock.call(2011), mock.call(2012)])
        self.assertEqual([d["up"] for d in report["devices"]], [True, False, False, True, False, False])

    def test_interface_request_resolves_only_mapped_lab_consoles(self):
        lab = app.get_lab("vrrp-gateway")
        with mock.patch.object(app, "read_state", return_value={"ports": {"SW1": 2011, "PC1": 2012}}), \
                mock.patch.object(app, "console", return_value=[("", "GE0/0/1 up up")]) as read:
            for name in ("SW2", "PC1", "unknown"):
                self.assertFalse(app.interface_status(lab, name)["ok"])
            self.assertTrue(app.interface_status(lab, "SW1")["ok"])
            read.assert_called_once()
            self.assertEqual(read.call_args.args, (2011, ["display interface brief"]))

    def test_interface_sample_includes_cist_and_rejects_mapping_changes(self):
        lab = app.get_lab("rstp")
        state = {"built_at": 42, "ports": {"SW1": 2011}}
        interface_output = "PHY: Physical\nInterface PHY Protocol\nGE0/0/1 up up"
        stp_output = "MSTID Port Role STP State\n0 GigabitEthernet0/0/1 ROOT FORWARDING"
        with mock.patch.object(app, "read_state", side_effect=[state, state]), \
                mock.patch.object(app, "console", return_value=[("interfaces", interface_output),
                                                                  ("stp", stp_output)]) as read:
            result = app.interface_status(lab, "SW1", with_stp=True, expected_state=state)
        self.assertTrue(result["ok"])
        self.assertEqual(result["ports"]["GE0/0/1"],
                         {"phy": "up", "protocol": "up", "role": "ROOT", "stp": "FORWARDING"})
        self.assertEqual(read.call_args.args[1], ["display interface brief", "display stp brief"])

        changed = {"built_at": 43, "ports": {"SW1": 2012}}
        with mock.patch.object(app, "read_state", side_effect=[state, changed]), \
                mock.patch.object(app, "console") as read:
            result = app.interface_status(lab, "SW1", with_stp=True, expected_state=state)
        self.assertFalse(result["ok"])
        self.assertIn("映射已改变", result["error"])
        read.assert_not_called()

    def test_interface_sampler_skips_a_device_with_an_active_web_terminal(self):
        lab = app.get_lab("rstp")
        with mock.patch.object(app, "read_state", return_value={"ports": {"SW1": 2011}}), \
                mock.patch.object(app.terminal_ws, "is_active", return_value=True), \
                mock.patch.object(app, "console") as read:
            result = app.interface_status(lab, "SW1")
        self.assertFalse(result["ok"])
        self.assertTrue(result["busy"])
        read.assert_not_called()

    def test_batch_sampling_keeps_one_build_mapping_and_reports_stale_results(self):
        lab = app.get_lab("rstp")
        state = {"built_at": 42, "ports": {"SW1": 2011, "SW2": 2012}}
        samples = {name: {"ok": True, "device": name, "ports": {}}
                   for name in ("SW1", "SW2")}
        with mock.patch.object(app, "read_state", side_effect=[state, state]), \
                mock.patch.object(app, "interface_status", side_effect=lambda _lab, name, **kw: samples[name]) as read:
            result = app.sample_interfaces(lab, ["SW1", "SW2", "SW1"])
        self.assertTrue(result["ok"])
        self.assertEqual(list(result["samples"]), ["SW1", "SW2"])
        self.assertTrue(all(call.kwargs["with_stp"] and call.kwargs["expected_state"] == state
                            for call in read.call_args_list))

        changed = {"built_at": 43, "ports": state["ports"]}
        with mock.patch.object(app, "read_state", side_effect=[state, changed]), \
                mock.patch.object(app, "interface_status", side_effect=lambda _lab, name, **kw: samples[name]):
            result = app.sample_interfaces(lab, ["SW1", "SW2"])
        self.assertFalse(result["ok"])
        self.assertIn("工程已变更", result["error"])

    def test_vrrp_grade_requires_observed_transition_on_current_build(self):
        lab = app.get_lab("vrrp-gateway")
        step = lab["steps"][7]
        lab["steps"] = [step, lab["steps"][9]]
        state = {"built_at": 42, "devices": [{"port": 2011}], "ports": {"SW1": 2011, "SW2": 2012}}
        master = 2012

        def read(port, cmds, *args, **kwargs):
            role = "Master" if port == master else "Backup"
            return [(cmds[0], f"10 {role} Vlanif10 Normal 192.168.10.254\nTotal:1 Master:1 Backup:0")]

        with mock.patch.object(app, "read_state", return_value=state), mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "console", side_effect=read), mock.patch.object(app.time, "sleep"):
            self.assertTrue(app.run_checks(lab, step)["ok"])
            master = 2011
            self.assertFalse(app.run_checks(lab, step, record=False)["ok"])
            self.assertEqual(app.grade(lab)["score"], 100)
            state["built_at"] += 1
            grade = app.grade(lab)
            self.assertEqual(grade["score"], 50)
            self.assertIn("本次搭建", grade["rows"][0]["fails"][0])
