"""Simulators and devices, through Xcode's own tools: `simctl` for simulators, `devicectl` for devices.

Neither looks at the screen or touches it; the runner does (runner.py). These do the rest: installing, files in an
app's container, screenshots, the lock, where the runner can be reached.
"""

import json
import re
import shutil
import tempfile
import time
from pathlib import Path, PurePosixPath

from .common import CtlError, Locked, run

_BUNDLE_RE = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")


def check_bundle_id(bundle_id):
    if not bundle_id or not _BUNDLE_RE.fullmatch(bundle_id):
        raise CtlError(f"Not a bundle id: {bundle_id or '(none)'}")
    return bundle_id


def simctl(*args, timeout=120, check=True):
    return run(["xcrun", "simctl", *args], timeout=timeout, check=check)


def devicectl(*args, timeout=120):
    """A devicectl command's JSON result."""
    with tempfile.TemporaryDirectory() as directory:
        out = Path(directory) / "out.json"
        run(["xcrun", "devicectl", *args, "--quiet", "--json-output", str(out)], timeout=timeout)
        try:
            return json.loads(out.read_text(encoding="utf-8")).get("result", {})
        except (OSError, ValueError) as err:
            raise CtlError(f"devicectl {' '.join(args[:3])}: unreadable answer: {err}") from None


def list_targets():
    """Booted simulators and connected devices: [{udid, name, kind, os, model, state}]."""
    found = []
    booted = json.loads(simctl("list", "devices", "booted", "-j"))["devices"]
    for runtime, sims in booted.items():
        version = re.search(r"iOS-(\d+)-(\d+)", runtime)
        for sim in sims:
            found.append({
                "udid": sim["udid"], "name": sim["name"], "kind": "simulator",
                "os": f"{version[1]}.{version[2]}" if version else runtime,
                "model": sim.get("deviceTypeIdentifier", "").rpartition(".")[2], "state": "booted",
            })  # fmt: skip
    try:
        devices = devicectl("list", "devices").get("devices", [])
    except CtlError:
        devices = []  # no devicectl, or it cannot list: simulators alone
    for d in devices:
        hardware, props, connection = d.get("hardwareProperties", {}), d.get("deviceProperties", {}), d.get("connectionProperties", {})
        if hardware.get("reality") != "physical" or hardware.get("platform") != "iOS":
            continue
        found.append({
            "udid": hardware.get("udid"), "name": props.get("name"), "kind": "device", "os": props.get("osVersionNumber"),
            "model": hardware.get("marketingName") or hardware.get("productType"),
            "state": "connected" if connection.get("tunnelState") == "connected" else connection.get("tunnelState") or "unavailable",
        })  # fmt: skip
    return found


def target_for(udid, kind):
    return Simulator(udid) if kind == "simulator" else Device(udid)


class Target:
    kind = None

    def __init__(self, udid):
        self.udid = udid

    @property
    def is_simulator(self):
        return self.kind == "simulator"

    def require_unlocked(self):
        if self.locked():
            raise Locked("The device is locked. Unlock it by hand, then run the command again.")


class Simulator(Target):
    kind = "simulator"

    def details(self):
        for runtime, sims in json.loads(simctl("list", "devices", "-j"))["devices"].items():
            for sim in sims:
                if sim["udid"] == self.udid:
                    version = re.search(r"iOS-(\d+)-(\d+)", runtime)
                    return {
                        "name": sim["name"], "kind": self.kind, "udid": self.udid, "state": sim["state"].lower(),
                        "model": sim.get("deviceTypeIdentifier", "").rpartition(".")[2],
                        "os": f"{version[1]}.{version[2]}" if version else runtime,
                    }  # fmt: skip
        raise CtlError(f"No simulator {self.udid}")

    def require_ready(self):
        if self.details()["state"] != "booted":
            raise CtlError(f"The simulator {self.udid} is not booted. Boot it: xcrun simctl boot {self.udid}")

    def locked(self):
        return False

    def runner_address(self):
        """Where the runner listens, and the computer connects: the simulator shares this computer's network."""
        return "127.0.0.1"

    def apps(self):
        """{bundle id: properties} of every app installed."""
        listed = run(["plutil", "-convert", "json", "-o", "-", "-"], input=simctl("listapps", self.udid))
        return json.loads(listed)

    def app_info(self, bundle_id):
        app = self.apps().get(check_bundle_id(bundle_id))
        if not app:
            return {"bundleId": bundle_id, "installed": False}
        return {
            "bundleId": bundle_id, "installed": True, "name": app.get("CFBundleDisplayName") or app.get("CFBundleName"),
            "version": app.get("CFBundleShortVersionString"), "build": app.get("CFBundleVersion"),
            "developer": app.get("IsDeveloperApp") == "1", "pid": self.pid(bundle_id),
        }  # fmt: skip

    def pid(self, bundle_id):
        out = simctl("spawn", self.udid, "launchctl", "list", check=False)
        m = re.search(rf"^(\d+)\s+\S+\s+UIKitApplication:{re.escape(bundle_id)}\[", out, re.M)
        return int(m[1]) if m else None

    def user_apps(self):
        return [b for b, app in self.apps().items() if app.get("ApplicationType") == "User"]

    def install(self, path):
        simctl("install", self.udid, str(path), timeout=300)

    def container(self, bundle_id):
        return Path(simctl("get_app_container", self.udid, check_bundle_id(bundle_id), "data").strip())

    def put_file(self, bundle_id, source, path):
        """Copy a file into an app's data container, at `path` inside it."""
        target = self.container(bundle_id) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    def get_file(self, bundle_id, path, destination):
        source = self.container(bundle_id) / path
        if not source.is_file():
            raise CtlError(f"No file {path} in the container of {bundle_id}")
        shutil.copyfile(source, destination)

    def read_prefs(self, bundle_id, name):
        """The app's preferences as the simulator's preferences daemon holds them now: the file can lag behind."""
        plist = self.container(bundle_id) / "Library" / "Preferences" / f"{name}.plist"
        if not plist.exists():
            return None
        return simctl("spawn", self.udid, "defaults", "export", str(plist), "-").encode()

    def list_files(self, bundle_id, path):
        folder = self.container(bundle_id) / path
        if not folder.is_dir():
            raise CtlError(f"No folder {path} in the container of {bundle_id}")
        return sorted(p.name + ("/" if p.is_dir() else "") for p in folder.iterdir())

    def screenshot(self, path):
        simctl("io", self.udid, "screenshot", str(path))

    def now(self):
        return time.time()  # the simulator has this computer's clock

    def recorder(self, video):
        """The command that records the screen into `video` until it receives SIGINT."""
        return ["xcrun", "simctl", "io", self.udid, "recordVideo", "--codec=h264", "--force", str(video)]

    def log_command(self, since, predicate):
        args = ["xcrun", "simctl", "spawn", self.udid, "log", "show", "--style", "compact", "--info", "--debug"]
        args += ["--start", since] if since else ["--last", "5m"]
        if predicate:
            args += ["--predicate", predicate]
        return args


class Device(Target):
    kind = "device"

    def _details(self):
        return devicectl("device", "info", "details", "--device", self.udid, timeout=60)

    def details(self):
        d = self._details()
        hardware, props = d.get("hardwareProperties", {}), d.get("deviceProperties", {})
        return {
            "name": props.get("name"), "kind": self.kind, "udid": self.udid,
            "model": hardware.get("marketingName") or hardware.get("productType"), "os": props.get("osVersionNumber"),
            "developerMode": props.get("developerModeStatus"),
            "connection": d.get("connectionProperties", {}).get("transportType"),
        }  # fmt: skip

    def require_ready(self):
        d = self._details()
        if d.get("connectionProperties", {}).get("tunnelState") != "connected":
            raise CtlError(f"The device {self.udid} is not connected. Connect it by cable and unlock it.")

    def locked(self):
        state = devicectl("device", "info", "lockState", "--device", self.udid, timeout=30)
        return bool(state.get("passcodeRequired"))

    def runner_address(self):
        """The device's address in the tunnel that Xcode keeps to it. The runner listens there and nowhere else, so it
        cannot be reached over Wi-Fi."""
        address = self._details().get("connectionProperties", {}).get("tunnelIPAddress")
        if not address:
            raise CtlError(f"No tunnel to the device {self.udid}. Connect it by cable, unlock it, and try again.")
        return address

    def apps(self):
        listed = devicectl("device", "info", "apps", "--device", self.udid, timeout=60).get("apps", [])
        return {app["bundleIdentifier"]: app for app in listed}

    def app_info(self, bundle_id):
        check_bundle_id(bundle_id)
        listed = devicectl("device", "info", "apps", "--device", self.udid, "--bundle-id", bundle_id, timeout=60).get("apps", [])
        if not listed:
            return {"bundleId": bundle_id, "installed": False}
        app = listed[0]
        return {
            "bundleId": bundle_id, "installed": True, "name": app.get("name"), "version": app.get("version"),
            "build": app.get("bundleVersion"), "developer": bool(app.get("builtByDeveloper")),
            "pid": self._pid(app.get("url")),
        }  # fmt: skip

    def _pid(self, url):
        if not url:
            return None
        processes = devicectl("device", "info", "processes", "--device", self.udid, timeout=60).get("runningProcesses", [])
        found = next((p for p in processes if p.get("executable", "").startswith(url)), None)
        return found.get("processIdentifier") if found else None

    def pid(self, bundle_id):
        return self.app_info(bundle_id).get("pid")

    def user_apps(self):
        return [b for b, app in self.apps().items() if app.get("removable")]

    def install(self, path):
        devicectl("device", "install", "app", "--device", self.udid, str(path), timeout=600)

    def put_file(self, bundle_id, source, path):
        devicectl(
            "device", "copy", "to", "--device", self.udid, "--source", str(source), "--destination", str(path),
            "--domain-type", "appDataContainer", "--domain-identifier", check_bundle_id(bundle_id), timeout=300,
        )  # fmt: skip

    def get_file(self, bundle_id, path, destination):
        devicectl(
            "device", "copy", "from", "--device", self.udid, "--source", str(path), "--destination", str(destination),
            "--domain-type", "appDataContainer", "--domain-identifier", check_bundle_id(bundle_id), timeout=300,
        )  # fmt: skip

    def read_prefs(self, bundle_id, name):
        """The app's preferences file. The system writes it a moment after the app changes a value."""
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / "prefs.plist"
            try:
                self.get_file(bundle_id, f"Library/Preferences/{name}.plist", copy)
            except CtlError:
                return None
            return copy.read_bytes() if copy.exists() else None

    def list_files(self, bundle_id, path):
        listed = devicectl(
            "device", "info", "files", "--device", self.udid, "--domain-type", "appDataContainer",
            "--domain-identifier", check_bundle_id(bundle_id), "--subdirectory", str(path), timeout=120,
        ).get("files", [])  # fmt: skip
        names = set()
        for f in listed:
            relative = PurePosixPath(f.get("relativePath") or f.get("name") or "")
            if relative.parts:
                names.add(relative.parts[0] + ("/" if len(relative.parts) > 1 else ""))
        return sorted(names)

    def screenshot(self, path):
        devicectl("device", "capture", "screenshot", "--device", self.udid, "--destination", str(path), timeout=60)

    def now(self):
        return time.time()  # devices keep network time; close enough for dates shown to the minute

    def recorder(self, video):
        return ["xcrun", "devicectl", "device", "capture", "screen-record", "--device", self.udid, "--destination", str(video)]

