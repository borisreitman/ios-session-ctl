"""The simulators and devices this computer knows, much like the hosts in ~/.ssh/config: a nickname, then its properties.

    devices.json, in the configuration directory
    {"sim": {"udid": "8DE281C8-...", "kind": "simulator", "port": 8790},
     "mini": {"udid": "00008110-...", "kind": "device", "port": 8791, "team": "ABCDE12345"}}

None can be used until it is here: `register-device` adds it, or the file may be edited by hand. `udid` and `kind` are
required. `port` is the one the runner listens on; it is filled in at registration. `team` is the Apple development team
that signs the runner for a device; it may instead be the default in config.json, or $IOS_SESSION_CTL_TEAM.
"""

import contextlib
import fcntl
import json
import os
import re
import socket

from .common import CtlError, config_directory, load_config, write_private

FILE = "devices.json"
FIRST_PORT = 8790
_TEAM_RE = re.compile(r"[A-Z0-9]{10}")


def _check(devices):
    """Raise ValueError unless every entry is whole, and each udid and port is one device's."""
    if not isinstance(devices, dict):
        raise ValueError("it must hold an object: {nickname: {properties}}")
    udids, ports = {}, {}
    for name, device in devices.items():
        if not isinstance(device, dict) or not isinstance(device.get("udid"), str) or not device["udid"]:
            raise ValueError(f'"{name}" needs "udid"')
        if device.get("kind") not in ("simulator", "device"):
            raise ValueError(f'"{name}" needs "kind": "simulator" or "device"')
        port = device.get("port")
        if "port" in device and not (type(port) is int and 1024 <= port <= 65535):
            raise ValueError(f'"{name}": "port" must be a number from 1024 to 65535')
        if "team" in device and not (isinstance(device["team"], str) and _TEAM_RE.fullmatch(device["team"])):
            raise ValueError(f'"{name}": "team" must be a team ID of 10 letters and digits')
        for seen, value, what in ((udids, device["udid"], "udid"), (ports, port, "port")):
            if value is None:
                continue
            if value in seen:
                raise ValueError(f'"{seen[value]}" and "{name}" have the same {what}')
            seen[value] = name


def check_team(team):
    if not _TEAM_RE.fullmatch(team or ""):
        raise CtlError(f"Not a team ID: '{team}'. It is 10 letters and digits, as Xcode shows under Signing & Capabilities.")
    return team


def team_for(device, env=None):
    """The team that signs the runner for a device: its own, else the default in config.json, else the environment."""
    env = os.environ if env is None else env
    team = device.get("team") or load_config(env).get("team") or env.get("IOS_SESSION_CTL_TEAM")
    if not team:
        raise CtlError(
            "No development team to sign the runner with. Give one: `register-device <nickname> --team <ID>`, "
            "or for every device: `config team <ID>`, or $IOS_SESSION_CTL_TEAM."
        )
    return check_team(team)


def bundle_prefix(device, env=None):
    """What the runner's bundle ids begin with. A device's must be unique to its team, so it holds the team ID."""
    configured = load_config(env).get("bundlePrefix")
    if configured:
        return configured
    return "ios-session-ctl.local" if device["kind"] == "simulator" else f"ios-session-ctl.{team_for(device, env)}"


def port_free(port):
    """Whether nothing listens on the port here. Connections that have just ended do not count, as the runner, which
    sets SO_REUSEADDR too, can listen all the same."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


class Devices:
    def __init__(self, config_dir=None):
        self.config_dir = config_dir or config_directory()
        self.file = self.config_dir / FILE

    def load(self):
        try:
            devices = json.loads(self.file.read_text(encoding="utf-8"))
            _check(devices)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as err:
            raise CtlError(f"Cannot read the devices in {self.file}: {err}") from None
        return devices

    def find(self, udid):
        """(nickname, properties) of the device with this udid, or (None, None)."""
        return next(((n, d) for n, d in self.load().items() if d["udid"] == udid), (None, None))

    def require(self, udid):
        name, device = self.find(udid)
        if not name:
            raise CtlError(f"{udid} is not registered. Run `ios-session-ctl register-device <nickname> {udid}`.")
        return name, device

    def register(self, nickname, udid, kind, port=None, team=None):
        """Define a device, or rename one already defined, keeping its properties. Returns (its nickname before,
        its properties)."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", nickname):
            raise CtlError(f"A nickname is up to 64 letters, digits, '.', '_' and '-', starting with a letter or digit: '{nickname}'")
        if port is not None and not (isinstance(port, int) and 1024 <= port <= 65535):
            raise CtlError("--port takes a number from 1024 to 65535")
        if team is not None:
            check_team(team)
        with self.changing() as devices:
            holder = devices.get(nickname)
            if holder and holder["udid"] != udid:
                raise CtlError(f"'{nickname}' is already {holder['udid']} (see {self.file})")
            before = next((n for n, d in devices.items() if d["udid"] == udid), None)
            device = devices.pop(before) if before else {"udid": udid}
            device["kind"] = kind
            taken = {d.get("port") for d in devices.values()}
            if port is not None:
                if port in taken:
                    owner = next(n for n, d in devices.items() if d.get("port") == port)
                    raise CtlError(f"port {port} is kept for {owner} (see {self.file})")
                device["port"] = port
            elif "port" not in device:
                device["port"] = next(p for p in range(FIRST_PORT, 65536) if p not in taken and port_free(p))
            if team is not None:
                device["team"] = team
            devices[nickname] = device
        return before, device

    @contextlib.contextmanager
    def changing(self):
        """The devices, to change: by one command at a time, and saved if the block succeeds."""
        self.config_dir.mkdir(parents=True, exist_ok=True)
        with open(self.config_dir / f"{FILE}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            devices = self.load()
            yield devices
            try:
                _check(devices)
            except ValueError as err:
                raise CtlError(f"Not saved to {self.file}: {err}") from None
            new = self.config_dir / f"{FILE}.new"
            write_private(new, f"{json.dumps(devices, indent=2, ensure_ascii=False)}\n")
            os.replace(new, self.file)
