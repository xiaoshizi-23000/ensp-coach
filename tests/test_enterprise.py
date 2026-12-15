import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app
import studio


class EnterpriseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for key, path in {"WORK_DIR": root, "HIST_DIR": root / "hist", "GRADES": root / "grades.json"}.items():
            patch = mock.patch.object(app, key, str(path))
            patch.start()
            self.addCleanup(patch.stop)
        env = mock.patch.dict(os.environ, {"ENSP_LAB_NO_OPEN": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.lab = app.get_lab("hcie-enterprise")
        self.timed = app.get_lab(self.lab["modes"]["timed"])
        self.fault = app.get_lab(self.lab["modes"]["troubleshoot"])

    def test_modes_share_wiring_but_use_separate_consoles_and_progress(self):
        states = []
        with mock.patch.object(app, "probe", return_value=False):
            for lab in (self.lab, self.timed, self.fault):
                self.assertEqual(studio.topology_hash(lab), studio.topology_hash(self.lab))
                state, _ = app.build(lab)
                ports = {port for port in state["ports"].values() if port}
                self.assertEqual(len(ports), 11)
                for used in states:
                    self.assertTrue(used.isdisjoint(ports))
                states.append(ports)
            app.bump(self.lab["id"], "s1", "answer")
            self.assertFalse(app.read_progress(self.timed["id"])["spent"])
            self.assertFalse(app.start_attempt(self.timed)["ok"])
        self.assertNotIn("training", app.public_lab(self.lab))
        self.assertNotIn("inject", app.public_lab(self.fault))
        self.assertFalse(any(s["focusDevices"] for s in app.public_lab(self.fault)["steps"]))
        self.assertNotIn("why", app.public_lab(self.timed)["steps"][0])
        self.assertIsNone(app.get_lab("bgp-rr-timed"))

    def test_shared_fault_plan_keeps_weighted_rubric_and_safeguards(self):
        shared, _ = studio.read_import_package(studio.zip_bytes(self.fault, []))
        self.assertEqual(shared["base"], self.fault["base"])
        self.assertEqual(shared["inject"], self.fault["inject"])
        self.assertEqual([s["keep"] for s in shared["steps"]], [s["keep"] for s in self.fault["steps"]])
        self.assertEqual(sum(s["points"] for s in shared["steps"]), 100)
        self.assertTrue(shared["verify_baseline"])
        with self.assertRaisesRegex(ValueError, "保护检查"):
            studio.sanitize_import_lab(dict(shared, steps=shared["steps"][:-1] + [dict(shared["steps"][-1], keep=[])]))
        shared["steps"][0]["points"] += 1
        with self.assertRaisesRegex(ValueError, "100"):
            studio.sanitize_import_lab(shared)

    def test_faults_wait_for_healthy_baseline_and_do_not_repeat(self):
        for lab in (self.fault, studio.read_import_package(studio.zip_bytes(self.fault, []))[0]):
            with self.subTest(lab=lab["id"]):
                self.check_fault_setup(lab)

    def check_fault_setup(self, lab):
        with mock.patch.object(app, "probe", return_value=False):
            app.build(lab)
        with mock.patch.object(app, "probe", return_value=True), mock.patch.object(app, "prompt_ready", return_value=True), \
                mock.patch.object(app.time, "sleep"), mock.patch.object(app, "_push_cmds", return_value=[]) as push, \
                mock.patch.object(app, "run_checks", side_effect=[{"ok": False, "results": []}, {"ok": True}]):
            self.assertFalse(app.inject_lab(lab)["ok"])
            self.assertEqual(push.call_count, len(lab["base"]))
            self.assertTrue(app.inject_lab(lab)["ok"])
            self.assertTrue(app.inject_lab(lab)["already"])
            self.assertEqual(push.call_count, len(lab["base"]) + len(lab["inject"]))

    def test_other_mode_cannot_supply_missing_exam_consoles(self):
        with mock.patch.object(app, "probe", return_value=False):
            practice, _ = app.build(self.lab)
            exam, _ = app.build(self.timed)
        with mock.patch.object(app, "probe", side_effect=lambda port, *args: port in practice["ports"].values()), \
                mock.patch.object(app, "Vrp") as connection:
            self.assertEqual(app.discover_ports(self.timed)["found"], [])
            connection.assert_not_called()
            self.assertFalse(app.start_attempt(self.timed)["ok"])
        exam["ports"]["P"] = exam["ports"]["PE1"]
        app.write_json(app.state_path(self.timed["id"]), exam)
        with mock.patch.object(app, "probe", return_value=True):
            self.assertFalse(app.start_attempt(self.timed)["ok"])

    def exam(self):
        exam = dict(self.timed, minutes=1, steps=[
            dict(id=sid, title=sid, points=points, check=[dict(dev="P", cmd="display version", expect="VRP")])
            for sid, points in [("s1", 35), ("s2", 65)]])
        with mock.patch.object(app, "probe", return_value=False):
            app.build(exam)
        self.assertFalse(app.run_checks(exam, exam["steps"][0])["ok"])
        self.assertFalse(app.grade(exam)["ok"])
        with mock.patch.object(app, "probe", return_value=True), mock.patch.object(app.time, "time", return_value=1000):
            self.assertTrue(app.start_attempt(exam)["ok"])
        return exam

    def test_timed_recheck_and_timeout_grade_once_even_if_devices_offline(self):
        exam = self.exam()
        with mock.patch.object(app.time, "time", return_value=1040), mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "console", return_value=[("display version", "VRP")]) as read:
            self.assertEqual(app.start_attempt(exam)["progress"]["attempt"]["deadline"], 1060)
            for step in exam["steps"]:
                self.assertTrue(app.run_checks(exam, step)["ok"])
            read.return_value = [("display version", "wrong")]
            result = app.run_checks(exam, exam["steps"][1])
            self.assertEqual(result["progress"]["done"], ["s1"])
        with mock.patch.object(app.time, "time", return_value=1070), mock.patch.object(app, "console") as read:
            self.assertFalse(app.run_checks(exam, exam["steps"][1])["ok"])
            report = app.grade(exam)
            self.assertTrue(report["expired"])
            self.assertEqual(report["score"], 35)
            self.assertEqual(report["elapsed"], 60)
            self.assertEqual(app.grade(exam), report)
            self.assertEqual(len([x for x in app.read_json(app.hist_path(exam["id"]), []) if x["type"] == "grade"]), 1)
            read.assert_not_called()

    def test_late_console_response_cannot_change_submission(self):
        exam = self.exam()

        def submit_before_return(*args, **kwargs):
            self.assertEqual(app.grade(exam)["score"], 0)
            return [("display version", "VRP")]

        with mock.patch.object(app.time, "time", return_value=1010), mock.patch.object(app, "probe", return_value=True), \
                mock.patch.object(app, "console", side_effect=submit_before_return):
            self.assertFalse(app.run_checks(exam, exam["steps"][0])["ok"])
            self.assertEqual(app.grade(exam)["score"], 0)
        with mock.patch.object(app, "probe", return_value=False):
            app.build(exam)
        self.assertNotIn("attempt", app.read_progress(exam["id"]))
        self.assertFalse(app.grade(exam)["ok"])
