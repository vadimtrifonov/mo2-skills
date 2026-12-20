from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "plugins"))
sys.path.insert(0, str(PROJECT / "plugins/mo2_install_mod"))
import client
import wire


def native_module():
    qt = SimpleNamespace(QSettings=object, QTimer=Mock(), QUrl=object, qVersion=lambda: "6.7.1")
    base = SimpleNamespace(IPluginInstallerSimple=object,
                           InstallResult=SimpleNamespace(SUCCESS=0, CANCELED=2, NOT_ATTEMPTED=4))
    spec = importlib.util.spec_from_file_location("mo2_install_mod.native_unit", PROJECT / "plugins/mo2_install_mod/native.py")
    module = importlib.util.module_from_spec(spec)
    modules = {"mobase": base, "PyQt6": SimpleNamespace(), "PyQt6.QtCore": qt,
               "mo2_install_mod.dialogs": SimpleNamespace(current=lambda: None),
               "mo2_install_mod.fomod": SimpleNamespace(), spec.name: module}
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


native = native_module()


class WireTests(unittest.TestCase):
    def test_names_and_ids(self):
        for name in ("Engine Fixes VR - Part 2", "A Mod (VR)", "Café"):
            self.assertEqual(wire.validate_name(name), name)
        for name in ("", "../Other", "C:\\Other", "Other ", "CON", "NUL.txt", "Other."):
            with self.subTest(name=name), self.assertRaises(wire.Error):
                wire.validate_name(name)
        self.assertEqual(wire.identifier("a" * 32), "a" * 32)
        with self.assertRaises(wire.Error):
            wire.identifier("../request")

    def test_json_publication_and_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "response.json"
            wire.write_json(path, {"name": "Café"})
            self.assertEqual(wire.read_json(path), {"name": "Café"})
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])
            with self.assertRaises(wire.Error):
                wire.read_json(path, limit=2)


class ClientTests(unittest.TestCase):
    def test_json_keeps_unicode_on_a_non_utf8_output_stream(self):
        text = 'Keep "Café & 猫"?'
        for failure in (False, True):
            with self.subTest(failure=failure):
                target = Mock()
                target.status.return_value = {"status": "needs_input", "dialog": {"text": text}}
                if failure:
                    target.status.side_effect = wire.Error("TEST_ERROR", text)
                output = io.BytesIO()
                stream = io.TextIOWrapper(output, encoding="ascii", write_through=True)
                with patch.object(client, "Client", return_value=target), redirect_stdout(stream):
                    code = client.main(["--instance", ".", "status"])
                result = json.loads(output.getvalue().decode("ascii"))
                self.assertEqual(code, 1 if failure else 2)
                self.assertEqual(result["error"]["message"] if failure else result["dialog"]["text"], text)

    def test_local_install_keeps_the_shared_command_and_exact_target(self):
        target = Mock()
        target.request.return_value = {"status": "accepted", "operation": "a" * 32}
        with patch.object(client, "Client", return_value=target), redirect_stdout(io.StringIO()):
            code = client.main(["--instance", ".", "install", "example.zip", "--local",
                                "--profile", "Test", "--replace", "Exact target", "--wait", "0"])
        self.assertEqual(code, 3)
        target.request.assert_called_once_with("install", archive=str(Path("example.zip").resolve()),
                                               profile="Test", name="Exact target", replace=True, local=True)
        target.wait.assert_not_called()

    def test_fomod_response_and_details_use_the_existing_operation(self):
        target = Mock()
        target.request.return_value = {"status": "needs_input", "operation": "a" * 32}
        target.status.return_value = target.request.return_value
        with patch.object(client, "Client", return_value=target), redirect_stdout(io.StringIO()):
            code = client.main(["--instance", ".", "respond", "a" * 32, "--view", "observed",
                                "--select", "0.1.2", "--deselect", "0.3.0", "--action", "next", "--wait", "0"])
            client.main(["--instance", ".", "status", "a" * 32, "--option", "0.1.2"])
        self.assertEqual(code, 2)
        target.request.assert_called_once_with("respond", operation="a" * 32, view="observed",
                                               select=["0.1.2"], deselect=["0.3.0"], action="next")
        target.status.assert_called_once_with("a" * 32, option="0.1.2")
        target.wait.assert_not_called()

    def test_ready_check_uses_one_live_request(self):
        target = object.__new__(client.Client)
        target.request = Mock(return_value={"status": "ready", "version": wire.VERSION})
        with patch.object(client, "read_json", side_effect=AssertionError("No file inventory needed")):
            self.assertEqual(target.status(None)["status"], "ready")
        target.request.assert_called_once_with("status", operation=None)

    def test_version_mismatch_blocks_readiness_and_installation(self):
        target = object.__new__(client.Client)
        target.session = "a" * 32
        target.endpoint = {"session": target.session, "pid": 1, "version": "0.0.0"}
        with patch.object(client, "alive", return_value=True), patch.object(client, "write_json") as write:
            with self.assertRaises(wire.Error) as caught:
                target.request("install")
        self.assertEqual(caught.exception.code, "VERSION_MISMATCH")
        write.assert_not_called()
        target.request = Mock(return_value=dict(target.endpoint, status="ready"))
        with self.assertRaises(wire.Error) as caught:
            target.status(None)
        self.assertEqual(caught.exception.context["expected_version"], wire.VERSION)

    def test_timeout_does_not_cancel_or_retry(self):
        target = object.__new__(client.Client)
        target.status = Mock()
        result = {"status": "installing", "operation": "a" * 32}
        expired = target.wait(result, 0)
        self.assertEqual(expired["status"], "installing")
        self.assertTrue(expired["wait_expired"])
        target.status.assert_not_called()

    def test_unknown_completion_has_operation_and_session(self):
        error = wire.Error("REQUEST_TIMEOUT", "No acknowledgement", operation="a" * 32, session="b" * 32)
        output = io.StringIO()
        with patch.object(client, "Client", side_effect=error), redirect_stdout(output):
            code = client.main(["--instance", ".", "status"])
        result = json.loads(output.getvalue())
        self.assertEqual(code, 3)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["operation"], "a" * 32)
        self.assertEqual(result["session"], "b" * 32)

    def test_locked_reply_does_not_repeat_installation(self):
        target = object.__new__(client.Client)
        target.folder = Path(tempfile.gettempdir())
        target.instance = "Test"
        target.session = "b" * 32
        target.endpoint = {"session": target.session, "pid": 1, "version": wire.VERSION}
        with patch.object(client, "alive", return_value=True), patch.object(client, "write_json") as send, \
                patch.object(client, "read_json", side_effect=[PermissionError(), {"status": "accepted"}]) as read:
            self.assertEqual(target.request("install", name="Example")["status"], "accepted")
        send.assert_called_once()
        self.assertEqual(read.call_args_list[0], read.call_args_list[1])

    def test_transport_read_error_keeps_the_installation_id(self):
        with tempfile.TemporaryDirectory() as folder:
            target = object.__new__(client.Client)
            target.folder = Path(folder)
            target.instance = folder
            target.session = "b" * 32
            target.endpoint = {"session": target.session, "pid": 1, "version": wire.VERSION}
            with patch.object(client, "alive", return_value=True), patch.object(client, "read_json", side_effect=OSError("Read failed")):
                with self.assertRaises(wire.Error) as caught:
                    target.request("install", name="Example")
            self.assertEqual(caught.exception.code, "CONNECTION_ERROR")
            operation = caught.exception.context["operation"]
            self.assertTrue((target.folder / "requests" / f"{operation}.json").exists())

    def test_interrupt_keeps_operation_ids_without_cancelling(self):
        for phase in ("publication", "waiting", "saved_status"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as folder:
                target = object.__new__(client.Client)
                target.folder = Path(folder)
                target.instance = folder
                target.session = "b" * 32
                target.operation = None
                target.endpoint = {"session": target.session, "pid": 1, "version": wire.VERSION}
                operation = "a" * 32
                def reply(path, limit=None):
                    if phase == "saved_status":
                        raise KeyboardInterrupt
                    return {"status": "accepted", "operation": path.stem, "session": target.session}
                def publish(path, value):
                    wire.write_json(path, value)
                    if phase == "publication":
                        raise KeyboardInterrupt
                arguments = (["status", operation] if phase == "saved_status" else
                             ["install", "archive.7z", "--profile", "Test", "--name", "Example"])
                output = io.StringIO()
                with patch.object(client, "Client", return_value=target), patch.object(client, "alive", return_value=True), \
                        patch.object(client, "read_json", side_effect=reply), patch.object(client, "write_json", side_effect=publish), \
                        patch.object(client.time, "sleep", side_effect=KeyboardInterrupt), redirect_stdout(output):
                    code = client.main(["--instance", folder, *arguments])
                result = json.loads(output.getvalue())
                self.assertEqual((code, result["status"], result["error"]["code"]), (3, "unknown", "INTERRUPTED"))
                self.assertEqual(result["session"], target.session)
                requests = list(target.folder.glob("requests/*.json"))
                if phase == "saved_status":
                    self.assertEqual(requests, [])
                else:
                    self.assertEqual(len(requests), 1)
                    request = wire.read_json(requests[0])
                    self.assertEqual(request["command"], "install")
                    operation = request["id"]
                self.assertEqual(result["operation"], operation)

    def test_finished_result_can_be_read_after_session_ends(self):
        with tempfile.TemporaryDirectory() as folder:
            target = object.__new__(client.Client)
            target.folder = Path(folder)
            target.request = Mock(side_effect=AssertionError("Should not contact MO2"))
            operation = "a" * 32
            wire.write_json(target.folder / "results" / f"{operation}.json", {"status": "complete"})
            self.assertEqual(target.status(operation), {"status": "complete"})


class OperationTests(unittest.TestCase):
    def job(self):
        return native.Installation("a" * 32, Path("archive.7z"), "Target", "Test", False, {}, None)

    def controller(self, job):
        controller = native.InstallMod()
        controller.active = job
        controller.session = "b" * 32
        controller.folder = Path(tempfile.gettempdir()) / "unused-install-mod-test"
        controller.organizer = Mock()
        controller.context = Mock()
        controller.target = Mock()
        return controller

    def test_request_read_sharing_failure_waits_without_dispatch_or_rejection(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = self.controller(None)
            controller.folder = Path(folder)
            controller.organizer.basePath.return_value = folder
            controller.drive_dialog = Mock()
            controller.dispatch = Mock(return_value={"status": "ready"})
            request = {"id": "c" * 32, "protocol": native.PROTOCOL, "session": controller.session,
                       "instance": folder, "expires": native.time.time() + 10, "command": "status"}
            path = controller.folder / "requests" / (request["id"] + ".json")
            wire.write_json(path, request)
            with patch.object(native, "read_json", side_effect=[PermissionError("Sharing violation"), request]):
                controller.poll()
                self.assertTrue(path.exists())
                self.assertEqual(controller.replies, {})
                controller.dispatch.assert_not_called()
                controller.poll()
            controller.dispatch.assert_called_once_with(request)
            self.assertFalse(path.exists())
            self.assertEqual(wire.read_json(controller.folder / "replies" / path.name), {"status": "ready"})

    def test_pending_response_is_neither_published_as_null_nor_dispatched_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = self.controller(None)
            controller.folder = Path(folder)
            controller.organizer.basePath.return_value = folder
            controller.drive_dialog = Mock()
            controller.dispatch = Mock(return_value=None)
            request = {"id": "c" * 32, "protocol": native.PROTOCOL, "session": controller.session,
                       "instance": folder, "expires": native.time.time() + 10, "command": "respond"}
            path = controller.folder / "requests" / (request["id"] + ".json")
            for _ in range(2):
                wire.write_json(path, request)
                controller.poll()
                self.assertFalse((controller.folder / "replies" / path.name).exists())
            controller.dispatch.assert_called_once_with(request)
            self.assertIsNone(controller.replies[request["id"]])

    def test_disabled_or_stopped_plugin_is_not_ready(self):
        controller = self.controller(self.job())
        controller.organizer.isPluginEnabled.return_value = False
        with self.assertRaises(native.Error) as caught:
            controller.dispatch({"command": "status"})
        self.assertEqual(caught.exception.code, "PLUGIN_DISABLED")
        controller.organizer.isPluginEnabled.return_value = True
        controller.accepting = False
        with self.assertRaises(native.Error) as caught:
            controller.dispatch({"command": "status"})
        self.assertEqual(caught.exception.code, "CONTROLLER_STOPPED")

    def test_cancel_before_start_never_enters_native_installation(self):
        job = self.job()
        job.cancel_requested = True
        controller = self.controller(job)
        controller.run(job)
        controller.organizer.installMod.assert_not_called()
        self.assertEqual(job.status, "cancelled")
        self.assertIsNone(controller.active)

    def test_unknown_native_completion_retains_ownership(self):
        job = self.job()
        controller = self.controller(job)
        def incomplete(*args):
            job.native_started = True
            raise RuntimeError("Native observation failed")
        controller.organizer.installMod.side_effect = incomplete
        controller.run(job)
        self.assertIs(controller.active, job)
        self.assertEqual(job.status, "needs_input")
        self.assertIsNone(job.guessed_name)
        self.assertFalse(controller.pending)

    def test_cancelled_native_call_leaves_its_files(self):
        job = self.job()
        controller = self.controller(job)
        with tempfile.TemporaryDirectory() as folder:
            written = Path(folder) / "installed.txt"
            def cancelled(*args):
                job.native_started = True
                written.write_text("New package content", encoding="utf-8")
                job.native_result = native.mobase.InstallResult.CANCELED
                self.assertIs(controller.active, job)
                self.assertFalse(controller.pending)
            controller.organizer.installMod.side_effect = cancelled
            controller.run(job)
            self.assertEqual(written.read_text(encoding="utf-8"), "New package content")
        self.assertEqual(job.status, "cancelled")
        self.assertIsNone(controller.active)

    def test_gui_hooks_do_not_complete_an_unrelated_job(self):
        job = self.job()
        job.native_started = True
        job.status = "needs_input"
        controller = self.controller(job)
        controller.onInstallationStart("other.7z", False, None)
        controller.onInstallationEnd(native.mobase.InstallResult.SUCCESS, None)
        self.assertIsNone(job.native_result)
        self.assertFalse(controller.isArchiveSupported(None))

    def test_preparation_error_never_calls_mo2(self):
        job = self.job()
        controller = self.controller(job)
        controller.context.side_effect = native.Error("WRONG_PROFILE", "Profile changed")
        controller.run(job)
        self.assertEqual(job.status, "failed")
        self.assertIsNone(controller.active)
        controller.organizer.installMod.assert_not_called()

    def test_native_return_interface_is_not_dereferenced_after_end_hook_refresh(self):
        job = self.job()
        job.source = {"repository": "Nexus"}
        controller = self.controller(job)
        returned = Mock()
        returned.name.side_effect = AssertionError("This interface was invalidated by an installer's refresh")
        def install(*args):
            controller.onInstallationStart(str(job.archive), False, None)
            controller.onInstallationEnd(native.mobase.InstallResult.SUCCESS, SimpleNamespace(name=lambda: job.name))
            return returned
        controller.organizer.installMod.side_effect = install
        controller.run(job)
        self.assertEqual(job.native_name, job.name)
        self.assertEqual(job.status, "verifying")
        self.assertIsNone(job.error)
        returned.name.assert_not_called()
        controller.organizer.onNextRefresh.assert_called_once()
        self.assertTrue(controller.organizer.onNextRefresh.call_args.args[1])
        controller.organizer.refresh.assert_not_called()
        self.assertGreater(job.metadata_deadline, native.time.monotonic())

    def test_metadata_wait_uses_saved_ids_not_qt_cache(self):
        before = ("[General]\nnotes=100% complete; café\n[Plugins]\nExample\\Choice=one\nExample\\choice=two\n"
                  "[installedFiles]\n1\\modid=42\n1\\fileid=100\nsize=1\n")
        saved = before.replace("size=1\n", "2\\modid=42\n2\\fileid=101\nsize=2\n")
        for outcome in ("saved", "timeout", "storage_error", "malformed"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as folder:
                job = self.job()
                job.source = {"modID": 42, "fileID": 101}
                job.status = "verifying"
                job.metadata_deadline = 30
                controller = self.controller(job)
                controller.organizer.modsPath.return_value = folder
                controller.refresh = Mock()
                path = Path(folder) / job.name / "meta.ini"
                path.parent.mkdir()
                original = before.replace("size=1", "size=invalid") if outcome == "malformed" else before
                if outcome != "storage_error":
                    path.write_text(original, encoding="utf-8-sig")
                # Qt already exposes the new IDs, but MO2 has not committed them yet.
                settings = Mock()
                settings.status.return_value = 0
                settings.sync.side_effect = lambda: path.write_text(saved, encoding="utf-8-sig")
                controller.ini = Mock(return_value=settings)
                controller.associations = Mock(return_value=[[42, 100], [42, 101]])
                with patch.object(native, "QSettings", SimpleNamespace(Status=SimpleNamespace(NoError=0))), \
                        patch.object(native.time, "monotonic", return_value=0) as clock, patch.object(native, "QTimer") as timer:
                    controller.wait_for_metadata(job)
                    controller.refresh.assert_not_called()
                    if outcome in {"saved", "timeout"}:
                        self.assertIs(controller.active, job)
                        self.assertFalse(controller.pending)
                        self.assertIsNone(job.error)
                        self.assertEqual(path.read_text(encoding="utf-8-sig"), before)
                        delay, callback = timer.singleShot.call_args.args
                        self.assertGreater(delay, 0)
                        if outcome == "saved":
                            path.write_text(saved, encoding="utf-8-sig")
                        else:
                            clock.return_value = 30
                        callback()
                        self.assertEqual(timer.singleShot.call_count, 1)
                    else:
                        timer.singleShot.assert_not_called()
                controller.ini.assert_not_called()
                controller.associations.assert_not_called()
                settings.sync.assert_not_called()
                if outcome == "saved":
                    controller.refresh.assert_called_once_with(job, controller.verify)
                    self.assertIs(controller.active, job)
                    self.assertFalse(controller.pending)
                else:
                    controller.refresh.assert_not_called()
                    self.assertIsNone(controller.active)
                    self.assertEqual(job.status, "failed")
                    self.assertEqual(job.error["code"], "VERIFY_FAILED")
                if outcome == "storage_error":
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(path.read_text(encoding="utf-8-sig"), saved if outcome == "saved" else original)

    def test_unresolved_error_prevents_success(self):
        job = self.job()
        job.error = {"code": "MO2_ERROR", "message": "Controller failed during installation"}
        controller = self.controller(job)
        controller.finish(job, "complete")
        result = controller.pending[controller.folder / "results" / f"{job.id}.json"]
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], job.error)
        self.assertIsNone(controller.active)

    def test_message_box_still_requires_input_without_an_automatic_answer(self):
        job = self.job()
        controller = self.controller(job)
        controller.native_owner = job
        detail = {"kind": "other", "title": "Installer question", "class": "QMessageBox",
                  "text": "Keep the package?", "informative_text": "Choose in MO2.",
                  "buttons": ["Keep", "Stop"]}
        controls = Mock()
        controls.describe.return_value = detail
        controls.cancel.return_value = False
        with patch.object(native, "dialogs", controls):
            controller.drive_dialog()
            self.assertEqual(job.status, "needs_input")
            self.assertEqual(job.snapshot(controller.session)["dialog"], detail)
            controls.cancel.assert_not_called()
            job.cancel_requested = True
            controller.drive_dialog()
        self.assertEqual(job.status, "needs_input")
        self.assertEqual(job.dialog, dict(detail, message="Cancel this dialog in MO2."))
        controls.accept_installer.assert_not_called()
        controls.replace.assert_not_called()
        self.assertIs(controller.active, job)

    def test_answered_dialog_clears_the_wait_without_losing_errors_or_cancellation(self):
        for next_kind in (None, "progress"):
            for pending in (None, "error", "cancel"):
                with self.subTest(next_kind=next_kind, pending=pending):
                    job = self.job()
                    controller = self.controller(job)
                    controller.native_owner = job
                    controls = Mock()
                    controls.describe.return_value = {"kind": "other", "title": "Continue?", "class": "QMessageBox"}
                    with patch.object(native, "dialogs", controls):
                        controller.drive_dialog()
                        self.assertEqual(job.status, "needs_input")
                        error = {"code": "MO2_ERROR", "message": "Controller failed"} if pending == "error" else None
                        job.error = error
                        job.cancel_requested = pending == "cancel"
                        controls.current.return_value = None if next_kind is None else object()
                        controls.describe.return_value = {"kind": "progress", "title": "Extracting", "class": "QProgressDialog"}
                        controls.cancel.return_value = True
                        controller.drive_dialog()
                    self.assertEqual(job.status, "needs_input" if error else "installing")
                    self.assertNotIn("dialog", job.snapshot(controller.session))
                    self.assertIs(job.error, error)
                    self.assertEqual(job.cancel_requested, pending == "cancel")
                    self.assertIs(controller.active, job)
                    self.assertIsNone(job.native_result)
                    controls.accept_installer.assert_not_called()
                    controls.replace.assert_not_called()

    def test_refresh_exceptions_retain_ownership_but_metadata_write_failure_finishes(self):
        for phase in ("first_refresh", "metadata_write", "register_refresh", "second_refresh"):
            with self.subTest(phase=phase):
                job = self.job()
                job.local = True
                job.native_started = True
                job.native_result = native.mobase.InstallResult.SUCCESS
                job.native_name = job.name
                job.status = "refreshing"
                controller = self.controller(job)
                controller.organizer.modsPath.return_value = tempfile.gettempdir()
                controller.organizer.installMod.return_value.name.return_value = job.name
                settings = Mock()
                settings.status.return_value = 1 if phase == "metadata_write" else 0
                controller.ini = Mock(return_value=settings)
                if phase == "register_refresh":
                    controller.organizer.onNextRefresh.side_effect = RuntimeError("Registration failed")
                else:
                    controller.organizer.refresh.side_effect = RuntimeError("Refresh failed")
                with patch.object(native, "QSettings", SimpleNamespace(Status=SimpleNamespace(NoError=0))):
                    if phase == "first_refresh":
                        controller.run(job)
                    else:
                        controller.apply_non_nexus_metadata(job)
                if phase == "metadata_write":
                    self.assertEqual(job.status, "failed")
                    self.assertIsNone(controller.active)
                    self.assertTrue(controller.pending)
                    controller.organizer.onNextRefresh.assert_not_called()
                else:
                    self.assertEqual(job.status, "needs_input")
                    self.assertIs(controller.active, job)
                    self.assertFalse(controller.pending)
                    with self.assertRaises(native.Error) as caught:
                        controller.dispatch({"command": "install"})
                    self.assertEqual(caught.exception.code, "MO2_BUSY")
                self.assertIsNotNone(job.error)

    def test_native_end_notice_is_a_handoff_until_the_call_returns(self):
        job = self.job()
        controller = self.controller(job)
        controls = Mock()
        detail = {"kind": "other", "class": "QMessageBox", "title": "Extraction cancelled"}
        controls.describe.return_value = detail
        def cancelled(*args):
            controls.current.return_value = object()
            controller.onInstallationStart(str(job.archive), False, None)
            job.cancel_requested = True
            controller.onInstallationEnd(native.mobase.InstallResult.CANCELED, None)
            controller.drive_dialog()
            self.assertEqual(job.status, "needs_input")
            self.assertEqual(job.dialog, detail)
            self.assertIs(controller.active, job)
            self.assertFalse(controller.pending)
            return None
        controller.organizer.installMod.side_effect = cancelled
        with patch.object(native, "dialogs", controls):
            controls.current.return_value = None
            controller.run(job)
        self.assertEqual(job.status, "cancelled")
        self.assertIsNone(job.error)
        self.assertIsNone(controller.active)
        self.assertTrue(job.cancel_requested)
        controls.cancel.assert_not_called()
        controls.accept_installer.assert_not_called()
        controls.replace.assert_not_called()

    def test_fomod_response_is_deferred_and_rejects_reentry(self):
        job = self.job()
        controller = self.controller(job)
        controller.native_owner = job
        controller.operations[job.id] = job
        controls, adapter, wizard = Mock(), Mock(), Mock()
        controls.kind.return_value = "fomod-plus"
        controls.describe.return_value = {"kind": "fomod-plus", "view": "next"}
        adapter.Wizard.return_value = wizard
        request = {"command": "respond", "id": "c" * 32, "operation": job.id, "view": "observed", "action": "next"}
        with patch.object(native, "dialogs", controls), patch.object(native, "fomod", adapter), patch.object(native, "QTimer") as timer:
            self.assertIsNone(controller.dispatch(request))
            self.assertTrue(job.responding)
            wizard.respond.assert_not_called()
            with self.assertRaises(native.Error) as caught:
                controller.dispatch(request)
            self.assertEqual(caught.exception.code, "NOT_WAITING")
            wizard.respond.side_effect = lambda *args: self.assertTrue(job.responding)
            timer.singleShot.call_args.args[1]()
        self.assertFalse(job.responding)
        wizard.respond.assert_called_once_with(request, job.name)
        self.assertEqual(controller.replies[request["id"]]["status"], "needs_input")
        self.assertIs(controller.active, job)

    def test_fomod_answer_failure_or_cancellation_does_not_release_the_operation(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                job = self.job()
                controller = self.controller(job)
                controller.native_owner = job
                controller.operations[job.id] = job
                controller.drive_dialog = Mock()
                adapter, controls, wizard = Mock(), Mock(), Mock()
                controls.kind.return_value = "fomod-plus"
                adapter.Wizard.return_value = wizard
                wizard.respond.side_effect = native.Error("CHOICE_REJECTED", "Native selection was not retained")
                request = {"command": "respond", "id": "c" * 32, "operation": job.id}
                with patch.object(native, "dialogs", controls), patch.object(native, "fomod", adapter), patch.object(native, "QTimer") as timer:
                    controller.dispatch(request)
                    job.cancel_requested = cancelled
                    timer.singleShot.call_args.args[1]()
                result = controller.replies[request["id"]]
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error"]["code"], "NOT_WAITING" if cancelled else "CHOICE_REJECTED")
                self.assertIsNone(job.error)
                self.assertIs(controller.active, job)
                self.assertFalse(job.responding)
                self.assertFalse(any(p.parent.name == "results" for p in controller.pending))
                if cancelled:
                    wizard.respond.assert_not_called()

    def test_old_refresh_callback_cannot_change_new_operation(self):
        old = self.job()
        current = self.job()
        controller = self.controller(current)
        controller.verify(old)
        controller.wait_for_metadata(old)
        controller.apply_non_nexus_metadata(old)
        controller.organizer.modList.assert_not_called()
        self.assertIs(controller.active, current)


class LocalTests(unittest.TestCase):
    job = OperationTests.job
    controller = OperationTests.controller

    def test_storage_and_metadata_source_are_selected_explicitly(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            downloads = root / "downloads"
            downloads.mkdir()
            nested_downloads = downloads / "nested"
            nested_downloads.mkdir()
            target = root / "mods/Target"
            target.mkdir(parents=True)
            controller = self.controller(self.job())
            controller.organizer.isPluginEnabled.return_value = True
            controller.organizer.profileName.return_value = "Test"
            controller.organizer.downloadsPath.return_value = str(downloads)
            controller.organizer.modsPath.return_value = str(root / "mods")
            controller.archive_source = Mock(return_value={})
            request = {"command": "install", "id": "a" * 32, "profile": "Test", "name": "Target", "replace": False}
            for directory, local, replacing, error in ((root, True, False, None),
                                                         (downloads, True, False, "INVALID_ARCHIVE"),
                                                         (nested_downloads, True, False, "INVALID_ARCHIVE"),
                                                         (root, False, False, "INVALID_ARCHIVE"),
                                                         (downloads, False, False, None),
                                                         (target, True, True, "INVALID_ARCHIVE")):
                with self.subTest(directory=directory, local=local, replacing=replacing):
                    archive = directory / "package.zip"
                    archive.write_bytes(b"Archive contents are read by MO2")
                    controller.active = None
                    controller.archive_source.reset_mock()
                    arguments = dict(request, archive=str(archive), local=local, replace=replacing)
                    if error:
                        with self.assertRaises(native.Error) as caught:
                            controller.dispatch(arguments)
                        self.assertEqual(caught.exception.code, error)
                    else:
                        result = controller.dispatch(arguments)
                        self.assertEqual((result["status"], result["local"]), ("accepted", local))
                        controller.archive_source.assert_called_once_with(archive, local)

    def test_local_metadata_clears_the_archive_before_reloading(self):
        job = self.job()
        job.local = True
        job.source = {"version": "1.2.3.0", "gameName": "SkyrimSE", "modID": 0, "repository": ""}
        controller = self.controller(job)
        controller.organizer.modsPath.return_value = tempfile.gettempdir()
        settings = Mock()
        settings.status.return_value = 0
        controller.ini = Mock(return_value=settings)
        controller.refresh = Mock()
        with patch.object(native, "QSettings", SimpleNamespace(Status=SimpleNamespace(NoError=0))):
            controller.apply_non_nexus_metadata(job)
        settings.setValue.assert_any_call("installationFile", "")
        settings.sync.assert_called_once_with()
        controller.refresh.assert_called_once_with(job, controller.verify)
        self.assertIsNone(job.error)

    def test_archive_and_upload_associations(self):
        job = self.job()
        job.local = True
        job.check_associations("", "", [])
        with self.assertRaises(native.Error):
            job.check_associations("", "stale.zip", [])

        job.local = False
        job.check_associations("archive.7z", "archive.7z", [])
        with self.assertRaises(native.Error):
            job.check_associations("stale.zip", "archive.7z", [])
        with self.assertRaises(native.Error):
            job.check_associations("archive.7z", "archive.7z", [[42, 101]])

        job.source = {"repository": "Nexus", "modID": 42, "fileID": 101}
        job.check_associations("archive.7z", "archive.7z", [[42, 101]])
        with self.assertRaises(native.Error):
            job.check_associations("archive.7z", "archive.7z", [[42, 100]])

    def test_fomod_layout_and_mod_root_metadata_are_checked_before_delegation(self):
        class Tree(list):
            def __init__(self, path, children=()):
                super().__init__(children)
                self.location = path
            def name(self): return self.location.rsplit("/", 1)[-1]
            def path(self, separator): return self.location
            def isDir(self): return True
        for metadata, config, enabled, fallback, error in (("Package/files/meta.ini", "Package/fomod/ModuleConfig.xml", True, False, None),
                                                           ("Package/meta.ini", "Package/fomod/ModuleConfig.xml", True, False, "INSTALLER_REQUIRED"),
                                                           ("meta.ini", "Package/fomod/ModuleConfig.xml", True, False, None),
                                                           (None, "Package/other/fomod/ModuleConfig.xml", True, False, "INSTALLER_REQUIRED"),
                                                           (None, "Package/fomod/ModuleConfig.xml", False, False, "INSTALLER_REQUIRED"),
                                                           (None, "Package/fomod/ModuleConfig.xml", True, True, "INSTALLER_REQUIRED")):
            with self.subTest(metadata=metadata, config=config, enabled=enabled, fallback=fallback):
                job = self.job()
                job.source = {"repository": "Nexus"}
                controller = self.controller(job)
                controller.organizer.isPluginEnabled.return_value = enabled
                controller.organizer.pluginSetting.return_value = fallback
                controller.check_fomod_files = Mock(return_value=True)
                tree = Tree("", [Tree("Package", [Tree("Package/fomod"), Tree("Package/files")])])
                entries = []
                for path in filter(None, [config, metadata]):
                    entry = Mock()
                    entry.name.return_value = path.rsplit("/", 1)[-1]
                    entry.path.return_value = path
                    entry.isFile.return_value = True
                    entry.detach.side_effect = lambda e=entry: entries.remove(e)
                    entries.append(entry)
                tree.find = lambda path: next((e for e in entries if e.path("/") == path), None)
                tree.walk = lambda callback: [callback("", entry) for entry in entries]
                with patch.object(native.mobase, "IFileTree", SimpleNamespace(CONTINUE=0), create=True), \
                        patch.object(native.mobase, "GuessQuality", SimpleNamespace(USER=3), create=True):
                    result = controller.install(Mock(), tree, "", 0)
                self.assertEqual(job.error["code"] if job.error else None, error, job.error)
                self.assertEqual(result, native.mobase.InstallResult.CANCELED if error else native.mobase.InstallResult.NOT_ATTEMPTED)
                if error:
                    controller.check_fomod_files.assert_not_called()
                else:
                    controller.check_fomod_files.assert_called_once_with(tree, config, "Package")

    def test_fomod_config_inspection_uses_an_orphan_copy_and_honors_cancellation(self):
        for extracted in ("config.xml", "", RuntimeError("Extraction failed")):
            with self.subTest(extracted=extracted):
                controller = self.controller(self.job())
                controller._manager = Mock()
                extract = controller._manager.return_value.extractFile
                if isinstance(extracted, Exception):
                    extract.side_effect = extracted
                else:
                    extract.return_value = extracted
                tree = Mock()
                copied = tree.createOrphanTree.return_value.copy.return_value
                with patch.object(native, "fomod") as adapter:
                    if isinstance(extracted, Exception):
                        with self.assertRaises(RuntimeError):
                            controller.check_fomod_files(tree, "wrapper/fomod/ModuleConfig.xml", "wrapper")
                    else:
                        self.assertEqual(controller.check_fomod_files(tree, "wrapper/fomod/ModuleConfig.xml", "wrapper"), bool(extracted))
                    if extracted == "config.xml":
                        adapter.check_destinations.assert_called_once_with(extracted, tree, "wrapper")
                    else:
                        adapter.check_destinations.assert_not_called()
                tree.find.assert_called_once_with("wrapper/fomod/ModuleConfig.xml")
                original, name = tree.createOrphanTree.return_value.copy.call_args.args
                self.assertIs(original, tree.find.return_value)
                self.assertRegex(name, r"^mo2-install-config-[0-9a-f]{32}\.xml$")
                extract.assert_called_once_with(copied, False)
                original.detach.assert_not_called()
                original.move.assert_not_called()

    def test_local_sidecar_supplies_version_and_optional_game(self):
        controller = self.controller(self.job())
        managed = controller.organizer.managedGame.return_value
        managed.gameShortName.return_value = "SkyrimVR"
        managed.validShortNames.return_value = ["Skyrim", "SkyrimSE"]
        games = {name.lower(): SimpleNamespace(gameShortName=lambda n=name: n) for name in ("SkyrimSE", "SkyrimVR", "Starfield")}
        controller.organizer.getGame.side_effect = lambda name: games.get(name.lower())
        version = Mock()
        version.canonicalString.return_value = "1.2.3.0"
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "package.7z"
            sidecar = Path(folder) / "package.7z.meta"
            sidecar.touch()
            for fields, game in (({"version": "1.2.3", "gameName": "skyrimse"}, "SkyrimSE"),
                                 ({"version": "1.2.3"}, "SkyrimVR"),
                                 ({"version": "1.2.3", "gameName": "Starfield"}, None),
                                 ({"version": ["1", "2"]}, None),
                                 ({"version": "1.2.3", "modID": "42"}, None),
                                 ({"version": "1.2.3", "directURL": "https://example.org/mod.7z"}, None)):
                with self.subTest(fields=fields):
                    settings = Mock()
                    settings.status.return_value = 0
                    settings.value.side_effect = fields.get
                    settings.contains.side_effect = fields.__contains__
                    controller.ini = Mock(return_value=settings)
                    with patch.object(native, "QSettings", SimpleNamespace(Status=SimpleNamespace(NoError=0))), \
                            patch.object(native.mobase, "VersionInfo", return_value=version, create=True):
                        if game:
                            result = controller.archive_source(archive, True)
                            self.assertEqual(result, {"version": "1.2.3.0", "gameName": game, "modID": 0, "repository": ""})
                        else:
                            with self.assertRaises(native.Error) as caught:
                                controller.archive_source(archive, True)
                            self.assertEqual(caught.exception.code, "INVALID_METADATA")
                    controller.ini.assert_called_once_with(sidecar)

    def test_nested_archive_cannot_replace_source_metadata(self):
        job = self.job()
        job.local = True
        job.source = {"version": "1.0.0.0"}
        job.guessed_name = Mock()
        controller = self.controller(job)
        tree = Mock()
        result = controller.install(Mock(), tree, "2.0.0", 0)
        self.assertEqual(result, native.mobase.InstallResult.CANCELED)
        self.assertEqual(job.error["code"], "INSTALLER_REQUIRED")
        self.assertEqual(job.source, {"version": "1.0.0.0"})
        tree.walk.assert_not_called()


if __name__ == "__main__":
    unittest.main()
