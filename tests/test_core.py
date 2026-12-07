"""Tests that need no simulator or device: stand-ins replace the runner and Xcode's tools."""

import base64
import json
import os
import socket
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ios_session_ctl import cli, devices, driver, runner, ui
from ios_session_ctl.common import CtlError
from ios_session_ctl.plugins import Plugins
from ios_session_ctl.recording import HIDDEN, Journal


def node(kind, frame, children=(), **attrs):
    return {"type": kind, "frame": list(frame), **attrs, **({"children": list(children)} if children else {})}


HOME = node("application", [0, 0, 390, 844], [
    node("window", [0, 0, 390, 844], [
        node("navigationBar", [0, 47, 390, 106], [node("staticText", [16, 104, 220, 40], label="Sample Home")], id="Sample Home"),
        node("other", [0, 0, 390, 844], [
            node("textField", [36, 208, 318, 22], id="name_input", placeholder="Your name", value="Your name"),
            node("button", [16, 245, 358, 52], [node("staticText", [36, 260, 60, 20], label="Greet")], id="greet_button", label="Greet"),
            node("button", [16, 300, 358, 52], [node("image", [344, 320, 7, 12], id="chevron.forward")], id="settings_button", label="Settings"),
            node("secureTextField", [36, 400, 318, 22], id="pin", value="••••"),
            node("button", [16, 450, 358, 52], id="erase_button", label="Erase data"),
            node("other", [357, 101, 30, 600], label="Vertical scroll bar, 1 page", value="0%"),
        ]),
    ]),
    node("window", [0, 0, 390, 844], [
        node("keyboard", [0, 560, 390, 226]),
        node("other", [0, 516, 390, 44], label="Typing Predictions"),
    ]),
], label="Sample")  # fmt: skip


def snapshot(tree=HOME, keyboard=None, alert=None):
    return ui.Snapshot.from_answer({"tree": tree, "keyboard": keyboard, "alert": alert}, "com.example.sample")


class SnapshotTest(unittest.TestCase):
    def test_lists_what_can_be_acted_on(self):
        s = snapshot()
        listed = [(e.type, e.id or e.label) for e in s.elements]
        self.assertIn(("textField", "name_input"), listed)
        self.assertIn(("button", "greet_button"), listed)
        # A button's own label and chevron are part of it, and a scroll bar is nothing to act on.
        self.assertNotIn(("staticText", "Greet"), listed)
        self.assertNotIn(("image", "chevron.forward"), listed)
        self.assertFalse(any("scroll bar" in e.label for e in s.elements))
        self.assertEqual([e.ref for e in s.elements], [f"e{n}" for n in range(1, len(s.elements) + 1)])

    def test_a_placeholder_is_not_a_value(self):
        field = snapshot().one("name_input")
        self.assertEqual(field.value, "")
        self.assertEqual(field.placeholder, "Your name")
        self.assertTrue(snapshot().has("Your name"))

    def test_password_values_are_hidden(self):
        self.assertEqual(snapshot().one("pin").value, ui.REDACTED)

    def test_targets(self):
        s = snapshot()
        self.assertEqual(s.one("Greet").id, "greet_button")  # the button, not the text inside it
        self.assertEqual(s.one("id:settings_button").label, "Settings")
        self.assertEqual(s.one("text:Erase data").id, "erase_button")
        self.assertEqual(s.one("greet").id, "greet_button")  # case is ignored last
        with self.assertRaises(CtlError):
            s.one("nothing")

    def test_keyboard_parts_are_left_out(self):
        s = snapshot(keyboard=[0, 560, 390, 226])
        self.assertFalse(any(e.label == "Typing Predictions" for e in s.elements))
        self.assertTrue(s.under_keyboard(ui.Element("button", "", "", "", "", [0, 600, 10, 10], [5, 605], True, False, "x")))

    def test_a_system_alert_is_added(self):
        alert = node("alert", [40, 300, 310, 200], [node("button", [40, 450, 155, 44], label="Allow")], label="Allow access?")
        s = snapshot(alert=alert)
        button = s.one("Allow")
        self.assertEqual(button.app, "com.apple.springboard")

    def test_signature_survives_printing(self):
        element = snapshot().one("greet_button")
        printed = json.loads(json.dumps(ui.describe_element(element)))
        self.assertEqual(ui.signature(printed), ui.signature(element))


def bmp(rows, top_down=True):
    """A 24-bit BMP of rows of (r, g, b)."""
    width, height = len(rows[0]), len(rows)
    pad = b"\0" * ((4 - width * 3 % 4) % 4)
    body = b"".join(b"".join(bytes((b, g, r)) for r, g, b in row) + pad for row in (rows if top_down else rows[::-1]))
    header = (b"BM" + (54 + len(body)).to_bytes(4, "little") + bytes(4) + (54).to_bytes(4, "little")
              + (40).to_bytes(4, "little") + width.to_bytes(4, "little")
              + (-height if top_down else height).to_bytes(4, "little", signed=True)
              + (1).to_bytes(2, "little") + (24).to_bytes(2, "little") + bytes(24))  # fmt: skip
    return header + body


class RemoteOriginTest(unittest.TestCase):
    PICKER = node("other", [0, 0, 375, 728], [node("searchField", [16, 64, 343, 44])], id="Browse View (Picker)")

    def test_the_host_view_where_the_picker_starts_again(self):
        tree = node("application", [0, 0, 375, 812], [node("other", [0, 50, 375, 728], [self.PICKER])])
        self.assertEqual(driver.remote_origin(tree, "Browse View (Picker)"), (0, 50))

    def test_a_picker_added_to_the_root_takes_the_place_of_its_empty_host(self):
        # The snapshot from the top missed the picker, so the runner added it to the root.
        host = node("other", [0, 0, 375, 812], [node("other", [0, 50, 375, 728], [node("other", [0, 50, 375, 728])])])
        tree = node("application", [0, 0, 375, 812], [host, self.PICKER])
        self.assertEqual(driver.remote_origin(tree, "Browse View (Picker)"), (0, 50))

    def test_at_the_top_without_a_host_and_missing(self):
        self.assertEqual(driver.remote_origin(node("application", [0, 0, 375, 812], [self.PICKER]), "Browse View (Picker)"), (0, 0))
        self.assertIsNone(driver.remote_origin(node("application", [0, 0, 375, 812]), "Browse View (Picker)"))


class PixelsTest(unittest.TestCase):
    RED, BLUE, WHITE = (255, 0, 0), (0, 0, 255), (255, 255, 255)

    def test_points_are_scaled_and_rows_read_either_way(self):
        rows = [[self.RED] * 3 + [self.BLUE] * 3] * 3 + [[self.WHITE] * 6] * 3  # 6 x 6 pixels, a 2 x 2 point screen
        for top_down in (True, False):
            pixels = ui.Pixels.from_bmp(bmp(rows, top_down), screen_width=2)
            self.assertEqual((pixels.scale, pixels.width, pixels.height), (3, 2, 2))
            self.assertEqual(pixels.rgb(0.5, 0.5), self.RED)
            self.assertEqual(pixels.rgb(1.5, 0.5), self.BLUE)
            self.assertEqual(pixels.rgb(1.5, 1.5), self.WHITE)
            self.assertEqual(pixels.rgb(9, -1), self.BLUE)  # clamped

    def test_not_a_bmp(self):
        with self.assertRaises(CtlError):
            ui.Pixels.from_bmp(b"\x89PNG" + bytes(60), screen_width=2)


class PickerTest(unittest.TestCase):
    def test_labels(self):
        now = datetime(2026, 12, 6, 12, 0)
        self.assertEqual(driver.picker_labels(datetime(2026, 12, 7, 0, 12), now), [
            "Photo, December 07, 12:12\u202fAM", "Photo, December 07, 00:12",
            "Screenshot, December 07, 12:12\u202fAM", "Screenshot, December 07, 00:12",
        ])  # fmt: skip
        self.assertEqual(driver.picker_labels(datetime(2018, 3, 30, 12, 14), now)[0], "Photo, March 30, 2018, 12:14 PM")

    def test_file_paths_stay_inside(self):
        self.assertEqual(driver.files_path("trip/report.pdf"), "trip/report.pdf")
        for bad in ("../x", "a/../b", ".hidden", "a b", ""):
            with self.assertRaises(CtlError):
                driver.files_path(bad)


class FakeContainer:
    """A device's app containers, for the probe's files: {(bundle id, path): text}. `answer` plays the app, answering
    a request as it is put there."""

    kind, is_simulator, udid = "device", False, "00008110-TEST"

    def __init__(self, files=None, answer=None):
        self.files = dict(files or {})
        self.answer = answer
        self.put = []

    def get_file(self, bundle_id, path, destination):
        if (bundle_id, path) not in self.files:
            raise CtlError(f"no {path}")
        Path(destination).write_text(self.files[(bundle_id, path)], encoding="utf-8")

    def put_file(self, bundle_id, source, path):
        request = json.loads(Path(source).read_text(encoding="utf-8"))
        self.put.append((bundle_id, path, request))
        if self.answer:
            self.files[(bundle_id, f"{driver.PROBE_DIR}/answers/{request['id']}.json")] = json.dumps(self.answer(request))

    def require_unlocked(self):
        pass


APP = "com.example.sample"


def probe_driver(files=None, answer=None):
    files = {(APP, f"{driver.PROBE_DIR}/{name}"): text for name, text in (files or {}).items()}
    return driver.Driver("t", FakeContainer(files, answer), mock.Mock(host="x.host"))


def record(t, message, **fields):
    return json.dumps({"t": t, "pid": 7, "message": message, **fields})


class ProbeTest(unittest.TestCase):
    INFO = json.dumps({"version": "1", "pid": 7, "started": 1700000000, "handlers": ["model", "fail"]})

    def test_device_logs_come_from_the_probe_in_order(self):
        since = datetime(2026, 12, 7, 1, 0, 0)
        t = since.timestamp()
        d = probe_driver({
            "probe.json": self.INFO,
            "log.1.jsonl": record(t - 60, "too early", source="stdout") + "\n" + record(t + 1, "rotated", source="stdout"),
            "log.jsonl": "\n".join([
                record(t + 3, "printed", source="stdout"),
                record(t + 2, "greeted Ada", source="log", level="info", subsystem="s.sample", category="SAMPLE"),
                '{"t": 17000',  # cut short as it was copied
            ]),
        })  # fmt: skip
        lines = d.logs(app=APP, since=since.strftime("%Y-%m-%d %H:%M:%S"))["lines"]
        self.assertEqual([line.rsplit("] ", 1)[1] for line in lines], ["rotated", "greeted Ada", "printed"])
        self.assertIn(" I 7 [s.sample:SAMPLE] greeted Ada", lines[1])
        self.assertIn(" - 7 [stdout] printed", lines[2])
        only = d.logs(app=APP, subsystem="s.sample", grep="/ada/")["lines"]
        self.assertEqual(len(only), 1)

    def test_an_app_without_the_probe_says_so(self):
        d = probe_driver()
        for call in (lambda: d.logs(app=APP), lambda: d.probe_state(APP), lambda: d.probe_call(APP, "model")):
            with self.assertRaisesRegex(CtlError, "has no probe"):
                call()

    def test_state(self):
        d = probe_driver({"probe.json": self.INFO, "state.json": json.dumps({"values": {"a": 1, "b": [2]}})})
        self.assertEqual(d.probe_state(APP), {"a": 1, "b": [2]})
        self.assertEqual(d.probe_state(APP, ["b", "c"]), {"b": [2]})

    def test_a_call_is_answered_by_the_app(self):
        def app(request):
            if request["name"] == "fail":
                return {"id": request["id"], "error": "no such thing"}
            return {"id": request["id"], "result": {"echo": request["arguments"]}}

        d = probe_driver({"probe.json": self.INFO}, answer=app)
        self.assertEqual(d.probe_call(APP, "model", {"n": 3}), {"echo": {"n": 3}})
        bundle_id, path, request = d.target.put[0]
        self.assertEqual((bundle_id, path), (APP, f"{driver.PROBE_DIR}/requests/{request['id']}.json"))
        with self.assertRaisesRegex(CtlError, "no such thing"):
            d.probe_call(APP, "fail")

    def test_a_call_to_a_handler_not_registered_is_not_sent(self):
        d = probe_driver({"probe.json": self.INFO})
        with self.assertRaisesRegex(CtlError, "registered: model, fail"):
            d.probe_call(APP, "erase")
        for bad in ("", "../x", "a b"):
            with self.assertRaisesRegex(CtlError, "Bad handler"):
                d.probe_call(APP, bad)
        self.assertEqual(d.target.put, [])

    def test_no_answer_is_a_timeout(self):
        d = probe_driver({"probe.json": self.INFO})
        with self.assertRaises(CtlError) as caught:
            d.probe_call(APP, "model", timeout=0.2)
        self.assertEqual(caught.exception.exit_code, 124)

    def test_cli_arguments(self):
        self.assertEqual(cli.probe_arguments(["n=3", "name=Ada", "ok=true", "list=[1,2]", "text=a=b"]),
                         {"n": 3, "name": "Ada", "ok": True, "list": [1, 2], "text": "a=b"})  # fmt: skip
        with self.assertRaises(CtlError):
            cli.probe_arguments(["novalue"])


class GuardTest(unittest.TestCase):
    def test_a_guarded_control_needs_yes(self):
        rules = [{"id": "erase_button", "reason": "erases"}]
        d = driver.Driver("t", mock.Mock(), mock.Mock(), guards_for=lambda app: rules)
        s = snapshot()
        with self.assertRaisesRegex(CtlError, "erases"):
            d.check_guards(s, s.one("erase_button").center)
        d.check_guards(s, s.one("greet_button").center)
        d.yes = True
        d.check_guards(s, s.one("erase_button").center)


class FakeRunner(threading.Thread):
    """The runner's side of the exchange, answering with `answer`."""

    def __init__(self, cli_key, answer):
        super().__init__(daemon=True)
        self.key = Ed25519PrivateKey.generate()
        self.public = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        self.cli_key = cli_key.public_key()
        self.answer = answer
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.requests = []

    def run(self):
        connection, _ = self.server.accept()
        with self.server, connection, connection.makefile("rwb") as f:
            theirs = json.loads(f.readline())["nonce"]
            mine = os.urandom(8).hex()
            signature = self.key.sign(f"runner\n{theirs}\n{mine}".encode())
            f.write((json.dumps({"nonce": mine, "signature": base64.b64encode(signature).decode()}) + "\n").encode())
            f.flush()
            line = f.readline()
            if not line:
                return  # the computer hung up: it did not trust this runner
            signed = json.loads(line)
            self.cli_key.verify(base64.b64decode(signed["signature"]), f"cli\n{theirs}\n{mine}\n{signed['request']}".encode())
            self.requests.append(json.loads(signed["request"]))
            f.write((json.dumps(self.answer) + "\n").encode())
            f.flush()


class ExchangeTest(unittest.TestCase):
    def test_signed_both_ways(self):
        key = Ed25519PrivateKey.generate()
        fake = FakeRunner(key, {"ok": True})
        fake.start()
        answer = runner.exchange("127.0.0.1", fake.port, key, fake.public, {"op": "ping"}, 5)
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(fake.requests, [{"op": "ping"}])

    def test_an_impostor_gets_no_request(self):
        key = Ed25519PrivateKey.generate()
        fake = FakeRunner(key, {"ok": True})
        fake.start()
        other = base64.b64encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw()).decode()
        with self.assertRaisesRegex(runner.ExchangeError, "not the runner"):
            runner.exchange("127.0.0.1", fake.port, key, other, {"op": "tap"}, 5)
        self.assertEqual(fake.requests, [])


class DevicesTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.registry = devices.Devices(self.dir)

    def test_register_rename_and_ports(self):
        with mock.patch.object(devices, "port_free", return_value=True):
            _, sim = self.registry.register("sim", "UDID-1", "simulator")
            _, phone = self.registry.register("phone", "UDID-2", "device", team="ABCDE12345")
            before, renamed = self.registry.register("iphone", "UDID-2", "device")
        self.assertEqual((sim["port"], phone["port"]), (devices.FIRST_PORT, devices.FIRST_PORT + 1))
        self.assertEqual(before, "phone")
        self.assertEqual(renamed["team"], "ABCDE12345")
        self.assertEqual(set(self.registry.load()), {"sim", "iphone"})

    def test_refusals(self):
        with mock.patch.object(devices, "port_free", return_value=True):
            self.registry.register("sim", "UDID-1", "simulator", port=9000)
            with self.assertRaises(CtlError):
                self.registry.register("sim", "UDID-9", "simulator")  # another's nickname
            with self.assertRaises(CtlError):
                self.registry.register("other", "UDID-2", "simulator", port=9000)  # another's port
            with self.assertRaises(CtlError):
                self.registry.register("phone", "UDID-3", "device", team="not a team")

    def test_team_comes_from_the_device_then_the_defaults(self):
        env = {"IOS_SESSION_CTL_CONFIG_DIR": str(self.dir)}
        self.assertEqual(devices.team_for({"team": "ABCDE12345"}, env), "ABCDE12345")
        with self.assertRaisesRegex(CtlError, "development team"):
            devices.team_for({}, env)
        self.assertEqual(devices.team_for({}, {**env, "IOS_SESSION_CTL_TEAM": "ZYXWV98765"}), "ZYXWV98765")
        self.assertEqual(devices.bundle_prefix({"kind": "device", "team": "ABCDE12345"}, env), "ios-session-ctl.ABCDE12345")
        self.assertEqual(devices.bundle_prefix({"kind": "simulator"}, env), "ios-session-ctl.local")


class PluginTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "demo.py").write_text(
            "class Plugin:\n"
            "    bundle_id = 'com.example.demo'\n"
            "    variants = r'^com\\.example\\.demo(\\.\\w+)*$'\n"
            "    guards = [{'id': 'delete'}]\n"
            "    def __init__(self, asc): self.asc = asc\n"
            "    def help(self): return {'namespace': 'demo'}\n"
            "    def say_hello(self, name): return f'hello {name} on {self.asc.bundle_id}'\n"
        )
        self.env = {"IOS_SESSION_CTL_CONFIG_DIR": str(self.dir / "config")}

    def test_methods_and_bundles(self):
        plugins = Plugins(flag_dirs=[self.dir], env=self.env)
        self.assertEqual(plugins.invoke("demo", ["say-hello", "Ada"], None), "hello Ada on com.example.demo")
        with self.assertRaises(CtlError):
            plugins.invoke("demo", ["say-hello"], None)  # too few
        with self.assertRaises(CtlError):
            plugins.invoke("demo", ["_private"], None)
        other = Plugins(flag_dirs=[self.dir], app="com.example.demo.dev", env=self.env)
        self.assertIn("com.example.demo.dev", other.invoke("demo", ["say-hello", "Ada"], None))

    def test_guards_cover_variants(self):
        plugins = Plugins(flag_dirs=[self.dir], env=self.env)
        self.assertEqual(plugins.guards_for("com.example.demo.beta"), [{"id": "delete"}])
        self.assertEqual(plugins.guards_for("com.other"), [])


class JournalTest(unittest.TestCase):
    def history(self, argv, code, typed_plain, output, hide=(), needs_success=False):
        folder = Path(tempfile.mkdtemp())
        history = folder / "h.jsonl"
        journal = Journal(argv)
        journal.driver = mock.Mock(typed_plain=typed_plain)
        journal.recording = {"started": journal.began, "history": str(history)}
        journal.hide(list(hide), needs_success)
        journal.output = output
        journal.finish(code)
        return json.loads(history.read_text())

    def test_what_is_typed_in_a_plain_field_is_kept(self):
        entry = self.history(["type", "e1", "Ada"], 0, [True], {"typed": "Ada"}, hide=["Ada"])
        self.assertEqual(entry["argv"], ["type", "e1", "Ada"])

    def test_a_password_is_redacted(self):
        entry = self.history(["type", "e1", "s3cret"], 0, [False], {"typed": "(password)"}, hide=["s3cret"])
        self.assertEqual(entry["argv"], ["type", "e1", HIDDEN])
        self.assertEqual(entry["output"], HIDDEN)

    def test_a_failed_plugin_call_is_redacted(self):
        entry = self.history(["plugin.x", "login", "pw"], 1, [], None, hide=["pw"], needs_success=True)
        self.assertEqual(entry["argv"], ["plugin.x", "login", HIDDEN])


class CliTest(unittest.TestCase):
    def test_global_options_stop_at_double_dash(self):
        options, rest = cli.parse_global(["-d", "sim", "launch", "com.a.b", "--", "--yes", "-d"])
        self.assertEqual(options["device"], "sim")
        self.assertFalse(options["yes"])
        self.assertEqual(rest, ["launch", "com.a.b", "--", "--yes", "-d"])
        _, positional = cli.parse_options(rest[1:], {}, "launch")
        self.assertEqual(positional, ["com.a.b", "--yes", "-d"])


if __name__ == "__main__":
    unittest.main()
