import os
import tempfile
import unittest
from unittest import mock

import app
import studio


class AppLogicTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        for name, value in {
            "WORK_DIR": self.folder.name,
            "HIST_DIR": os.path.join(self.folder.name, "hist"),
            "GRADES": os.path.join(self.folder.name, "grades.json"),
        }.items():
            patcher = mock.patch.object(app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.lab = {
            "id": "logic-test", "title": "Logic test",
            "devices": [{"name": "R1", "model": "AR2220"}], "links": [],
        }
        self.step = {
            "id": "s1", "title": "Check reachability",
            "check": [{"dev": "R1", "cmd": "ping -c 3 192.0.2.1",
                       "expect": "0.00% packet loss", "timeout": 40, "attempts": 1}],
        }
        self.state = {"ports": {"R1": 2000},
                      "devices": [{"name": "R1", "model": "AR2220", "port": 2000}]}

    def test_total_packet_loss_fails_without_completing_step(self):
        with mock.patch.object(app, "read_state", return_value=self.state), \
                mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "console", return_value=[
                    (self.step["check"][0]["cmd"], "100.00% packet loss")]):
            result = app.run_checks(self.lab, self.step)
        self.assertFalse(result["ok"])
        self.assertEqual(app.read_progress(self.lab["id"])["done"], [])

    def test_check_timeout_reaches_the_device_command(self):
        client = mock.Mock()
        client.cmd.return_value = "0.00% packet loss"
        with mock.patch.object(app, "read_state", return_value=self.state), \
                mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "Vrp", return_value=client):
            result = app.run_checks(self.lab, self.step)
        self.assertTrue(result["ok"])
        self.assertIn(mock.call(self.step["check"][0]["cmd"], 40), client.cmd.call_args_list)
        client.close.assert_called_once()

    def test_console_closes_after_command_failure(self):
        client = mock.Mock()
        client.cmd.side_effect = RuntimeError("console disconnected")
        with mock.patch.object(app, "Vrp", return_value=client):
            with self.assertRaises(RuntimeError):
                app.console(2000, ["display version"])
        client.close.assert_called_once()

    def test_failed_injection_aborts_checks_and_grading(self):
        self.lab.update(mode="troubleshoot", inject={"R1": ["shutdown"]},
                        steps=[self.step])
        with mock.patch.object(app, "read_state", return_value=self.state), \
                mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "inject_lab", return_value={"ok": False, "error": "inject failed"}), \
                mock.patch.object(app, "console") as console:
            result = app.run_checks(self.lab, self.step)
            grade = app.grade(self.lab)
        self.assertFalse(result["ok"])
        self.assertEqual(grade["error"], "inject failed")
        console.assert_not_called()
        self.assertFalse(os.path.exists(app.GRADES))

    def test_empty_checks_and_apply_do_not_succeed(self):
        with mock.patch.object(app, "read_state", return_value=self.state):
            self.assertFalse(app.run_checks(self.lab, {"id": "s1", "check": []})["ok"])
            self.assertFalse(app.apply_step(self.lab, {"apply": {}})["ok"])
            self.assertFalse(app.apply_step(self.lab, {"apply": {"R1": []}})["ok"])
        self.assertEqual(app.read_progress(self.lab["id"])["done"], [])

    def test_all_steps_pass_for_exactly_100_points(self):
        self.lab["steps"] = [dict(self.step, id=f"s{i}") for i in range(9)]
        with mock.patch.object(app, "read_state", return_value=self.state), \
                mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "run_checks", return_value={"ok": True, "results": []}):
            result = app.grade(self.lab)
        self.assertEqual(result["score"], 100)

    def test_sandbox_cannot_be_graded(self):
        self.lab["mode"] = "sandbox"
        self.assertFalse(app.grade(self.lab)["ok"])
        self.assertFalse(os.path.exists(app.GRADES))

    def test_snapshot_restore_reads_string_output_and_verifies_it(self):
        config = "#\nsysname R1\n#\ninterface GigabitEthernet0/0/0\n ip address 10.0.0.1 24\n#\nreturn\n<R1>"
        snapshot = {"topologyHash": studio.topology_hash(self.lab),
                    "devices": {"R1": {"model": "AR2220", "config": config}}}
        client = mock.Mock()
        client.cmd.side_effect = lambda command, timeout: config if command == "display current-configuration" else "<R1>"
        with mock.patch.object(app, "read_state", return_value=self.state), \
                mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "Vrp", return_value=client), \
                mock.patch.object(app.time, "sleep"):
            result = app.restore_lab_snapshot(self.lab, snapshot)
        self.assertTrue(result["ok"], result["report"])
        client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
