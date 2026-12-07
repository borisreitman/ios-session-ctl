"""The resident runner: a UI test that stays running on the simulator or device, and looks, taps and types for us.

    CLI --TCP (the simulator's 127.0.0.1, or the device's tunnel address)--> runner (XCUITest) --> any app

It is built on this computer from runner/, and started by `xcodebuild test-without-building`, which must keep running:
the test lives as long as that process. Each start makes the runner a new key, which it prints in xcodebuild's output.
This computer's public key goes to it in the environment, and only requests signed with this computer's key are obeyed.
"""

import base64
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .common import CtlError, Locked, cache_directory, config_directory, run, write_private
from .devices import bundle_prefix, port_free, team_for

SOURCE = Path(__file__).resolve().parent.parent / "runner"
IDLE_MINUTES = 10
START_TIMEOUT = 240  # a device's first start installs the runner and prepares it
# Buttons the runner may press while the host app does a job: the photo library's prompts.
HOST_ALLOW = ["Allow Full Access", "Allow Access to All Photos", "Allow", "Delete"]


def computer_key(directory=None):
    """This computer's Ed25519 key, made on first use. The private half stays in this file."""
    file = Path(directory or config_directory()) / "runner-key.pem"
    if not file.exists():
        pem = Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        file.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass  # another command made it just now
        else:
            with os.fdopen(handle, "wb") as out:
                out.write(pem)
    return serialization.load_pem_private_key(file.read_bytes(), password=None)


def raw_public(private_key):
    return base64.b64encode(private_key.public_key().public_bytes_raw()).decode()


class ExchangeError(Exception):
    def __init__(self, message, sent):
        super().__init__(message)
        self.sent = sent  # whether the request had gone, and so may have been acted on


def exchange(address, port, private_key, runner_key, request, timeout):
    """One signed request. What answers has to sign with the runner's key before the request is sent."""
    deadline = time.monotonic() + timeout
    sent = False
    nonce = os.urandom(16).hex()
    received = b""

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left

    def send(connection, message):
        connection.settimeout(remaining())
        connection.sendall(f"{json.dumps(message)}\n".encode())

    def receive(connection):
        nonlocal received
        while b"\n" not in received:
            connection.settimeout(remaining())
            chunk = connection.recv(1 << 20)
            if not chunk:
                raise ExchangeError("the connection closed without an answer", sent)
            received += chunk
        line, _, received = received.partition(b"\n")
        return json.loads(line.decode("utf-8", "replace"))

    try:
        with socket.create_connection((address, port), timeout=min(5, remaining())) as connection:
            send(connection, {"nonce": nonce})
            hello = receive(connection)
            theirs = str(hello["nonce"])
            try:
                Ed25519PublicKey.from_public_bytes(base64.b64decode(runner_key)).verify(
                    base64.b64decode(str(hello.get("signature"))), f"runner\n{nonce}\n{theirs}".encode()
                )
            except InvalidSignature:
                raise ExchangeError("what answered is not the runner this computer started", sent) from None
            body = json.dumps(request)
            signature = base64.b64encode(private_key.sign(f"cli\n{nonce}\n{theirs}\n{body}".encode())).decode()
            sent = True
            send(connection, {"request": body, "signature": signature})
            return receive(connection)
    except ExchangeError:
        raise
    except TimeoutError:
        raise ExchangeError(f"no answer in {timeout:g} s", sent) from None
    except OSError as err:
        raise ExchangeError(str(err), sent) from None
    except Exception as err:
        raise ExchangeError(f"bad answer: {err!r}", sent) from None


class Stale(CtlError):
    """The element is not where it was: the screen changed."""


def source_digest(source=SOURCE):
    """What the runner is built from, so that a build can be told to be out of date."""
    digest = hashlib.sha256()
    for path in sorted(source.rglob("*")):
        if path.is_file() and "xcuserdata" not in path.parts and path.name != ".DS_Store":
            digest.update(str(path.relative_to(source)).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def _alive(pid):
    if not pid:
        return False
    out = run(["ps", "-p", str(int(pid)), "-o", "command="], check=False).strip()
    return "test-without-building" in out


class Runner:
    def __init__(self, nickname, device, target, cache_dir=None, config_dir=None, send=exchange):
        """device: its entry in devices.json. target: xcrun.Simulator or xcrun.Device."""
        self.nickname = nickname
        self.device = device
        self.target = target
        self.folder = Path(cache_dir or cache_directory()) / "runner" / target.udid
        self.config_dir = config_dir
        self._key = None
        self._send = send

    # ---- what is known about it ------------------------------------------------------------------------------

    @property
    def key(self):
        if self._key is None:
            self._key = computer_key(self.config_dir)
        return self._key

    @property
    def state_file(self):
        return self.folder / "state.json"

    def load(self):
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, **changes):
        state = {**self.load(), **changes}
        write_private(self.state_file, json.dumps(state, indent=2))
        return state

    @property
    def prefix(self):
        return bundle_prefix(self.device)

    @property
    def host(self):
        """The host app's bundle id: it holds the test pictures and files."""
        return f"{self.prefix}.host"

    # ---- talking to it ---------------------------------------------------------------------------------------

    def ask(self, op, wait=30, repeatable=False, **params):
        """Send a request to the running runner and return its answer, waiting up to `wait` seconds. An answer
        with an error is raised."""
        state = self.load()
        if not state.get("runnerKey"):
            raise CtlError("The runner is not running. Run `ios-session-ctl runner start`.")
        request = {"op": op, **params}
        try:
            answer = self._send(state["address"], state["port"], self.key, state["runnerKey"], request, wait)
        except ExchangeError as err:
            if repeatable and not err.sent:
                raise CtlError(f"The runner does not answer: {err}") from None
            what = "may have been done" if err.sent else "was not sent"
            raise CtlError(f"The runner did not answer the {op} request, which {what}: {err}") from None
        if "error" in answer:
            if answer.get("code") == "stale":
                raise Stale(f"Stale: {answer['error']}. Run `snapshot` again.")
            raise CtlError(f"{op}: {answer['error']}")
        return answer

    def ping(self):
        try:
            return self.ask("ping", wait=5, repeatable=True)
        except CtlError:
            return None

    def require(self):
        """Make sure the runner answers, starting it again if it has stopped by itself."""
        state = self.load()
        if not state.get("xctestrun"):
            raise CtlError(f"No runner on {self.nickname}. Run `ios-session-ctl runner install` once.")
        if state.get("stopped"):
            raise CtlError("The runner was stopped. Run `ios-session-ctl runner start`.")
        if self.ping():
            return
        self.start(idle_minutes=state.get("idleMinutes"))

    # ---- building, starting, stopping ------------------------------------------------------------------------

    def build(self):
        """Build the runner and its host app for this device. Returns the state to keep."""
        derived = self.folder / "derived"
        destination = "generic/platform=iOS Simulator" if self.target.is_simulator else f"id={self.target.udid}"
        args = [
            "xcodebuild", "build-for-testing", "-project", str(SOURCE / "ISCRunner.xcodeproj"), "-scheme", "ISCRunner",
            "-destination", destination, "-derivedDataPath", str(derived), f"ISC_BUNDLE_PREFIX={self.prefix}",
        ]  # fmt: skip
        if not self.target.is_simulator:
            args += ["-allowProvisioningUpdates", f"DEVELOPMENT_TEAM={team_for(self.device)}"]
        digest = source_digest()
        for attempt in range(2):
            try:
                run(args, timeout=900)
                break
            except CtlError as err:
                # Xcode can make a provisioning profile and then not find it, the first time: once more finds it.
                if attempt or "Provisioning Profiles" not in str(err):
                    raise CtlError(f"The runner did not build. {err}") from None
        products = derived / "Build" / "Products"
        platform = "iphonesimulator" if self.target.is_simulator else "iphoneos"
        runs = sorted(products.glob(f"ISCRunner_{platform}*.xctestrun"), key=lambda p: p.stat().st_mtime)
        if not runs:
            raise CtlError(f"The build made no .xctestrun file in {products}")
        host = products / f"Debug-{platform}" / "ISCHost.app"
        return {"xctestrun": str(runs[-1]), "hostApp": str(host), "source": digest, "prefix": self.prefix}

    def install(self, idle_minutes=None):
        """Build the runner, put it and its host app on the device, and start it."""
        self.target.require_ready()
        self.target.require_unlocked()
        self.stop(quiet=True)
        built = self.build()
        self.target.install(built["hostApp"])
        self.save(**built, stopped=False)
        return {"installed": True, **self.start(idle_minutes=idle_minutes)}

    def upgrade(self, force=False):
        state = self.load()
        if not force and state.get("source") == source_digest() and state.get("prefix") == self.prefix:
            return {"upgraded": False, "note": "The runner is up to date. --force rebuilds it anyway."}
        return {"upgraded": True, **self.install(idle_minutes=state.get("idleMinutes"))}

    def start(self, idle_minutes=None):
        state = self.load()
        if not state.get("xctestrun") or not Path(state["xctestrun"]).exists():
            raise CtlError(f"No runner built for {self.nickname}. Run `ios-session-ctl runner install`.")
        if idle_minutes is not None and not (isinstance(idle_minutes, (int, float)) and idle_minutes > 0):
            raise CtlError("--idle takes a number of minutes")
        idle_minutes = idle_minutes or state.get("idleMinutes") or IDLE_MINUTES
        self.target.require_ready()
        self.target.require_unlocked()
        self._end(state)
        port = self.device["port"]
        address = self.target.runner_address()
        # A runner that has just been stopped can hold the port a moment longer.
        for _ in range(40 if self.target.is_simulator else 0):
            if port_free(port):
                break
            time.sleep(0.25)
        if self.target.is_simulator and not port_free(port):
            raise CtlError(f"Port {port} is in use by another program, so the runner cannot listen there. "
                           f"Give {self.nickname} another: register-device {self.nickname} --port <number>")
        env = {
            **os.environ,
            "TEST_RUNNER_ISC_PORT": str(port), "TEST_RUNNER_ISC_BIND": address,
            "TEST_RUNNER_ISC_CLI_KEY": raw_public(self.key), "TEST_RUNNER_ISC_IDLE": str(int(idle_minutes * 60)),
            "TEST_RUNNER_ISC_HOST": f"{state.get('prefix', self.prefix)}.host",
        }  # fmt: skip
        log = self.folder / "runner.log"
        self.folder.mkdir(parents=True, exist_ok=True)
        if state.get("dirty") and _cleaned_on_exit(log):
            state = self.save(dirty=False)
        with open(log, "w") as out:
            process = subprocess.Popen(
                ["xcodebuild", "test-without-building", "-xctestrun", state["xctestrun"], "-destination", f"id={self.target.udid}"],
                stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, start_new_session=True,
            )  # fmt: skip
        ready = self._wait_ready(process, log)
        state = self.save(
            pid=process.pid, address=address, port=port, runnerKey=ready["key"], version=ready.get("version"),
            started=time.time(), idleMinutes=idle_minutes, stopped=False, log=str(log),
        )  # fmt: skip
        cleaned = self.cleanup() if state.get("dirty") else None
        return {"running": True, "port": port, "address": address, "pid": process.pid, "idleMinutes": idle_minutes,
                **({"cleaned": cleaned} if cleaned else {})}  # fmt: skip

    def _wait_ready(self, process, log):
        end = time.monotonic() + START_TIMEOUT
        while time.monotonic() < end:
            text = log.read_text(encoding="utf-8", errors="replace")
            ready = re.search(r"^ISC-READY (\{.*\})$", text, re.M)
            if ready:
                return json.loads(ready[1])
            failed = re.search(r"^ISC-FAILED (.*)$", text, re.M)
            if failed or process.poll() is not None:
                self._kill(process.pid)
                reason = failed[1] if failed else _xcodebuild_failure(text)
                raise CtlError(f"The runner did not start: {reason}. See {log}")
            if "Unlock" in text and self.target.locked():
                self._kill(process.pid)
                raise Locked("The device is locked, so the runner cannot start. Unlock it and try again.")
            time.sleep(0.5)
        self._kill(process.pid)
        raise CtlError(f"The runner did not start in {START_TIMEOUT} s. See {log}", exit_code=124)

    def _kill(self, pid):
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        for _ in range(20):
            if not _alive(pid):
                return
            time.sleep(0.25)
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def _end(self, state):
        """End a runner this computer started, asking it first."""
        if state.get("runnerKey") and self.ping():
            try:
                self.ask("stop", wait=10)
            except CtlError:
                pass
        pid = state.get("pid")
        for _ in range(40):
            if not _alive(pid):
                break
            time.sleep(0.25)
        else:
            self._kill(pid)

    def stop(self, quiet=False):
        state = self.load()
        if not state:
            if quiet:
                return {"stopped": False}
            raise CtlError(f"No runner on {self.nickname}.")
        self._end(state)
        self.save(stopped=True, runnerKey=None, pid=None)
        return {"stopped": True}

    def status(self):
        state = self.load()
        if not state.get("xctestrun"):
            return {"installed": False, "note": "Run `ios-session-ctl runner install`."}
        answer = self.ping()
        result = {
            "installed": True, "running": bool(answer), "stopped": bool(state.get("stopped")),
            "port": state.get("port"), "address": state.get("address"), "idleMinutes": state.get("idleMinutes"),
            "hostApp": f"{state.get('prefix')}.host", "log": state.get("log"),
        }  # fmt: skip
        if answer:
            result["seconds"] = round(answer.get("seconds", 0))
        if state.get("source") != source_digest():
            result["warning"] = "The runner's source has changed since it was built. Run `runner upgrade`."
        return result

    # ---- the host app's jobs: test pictures and files --------------------------------------------------------

    def host_job(self, *arguments, timeout=60):
        answer = self.ask("host", wait=timeout + 10, arguments=["-isc-op", *arguments], allow=HOST_ALLOW, timeout=timeout)
        result = answer.get("result", {})
        if not result.get("ok"):
            raise CtlError(f"The host app could not {arguments[0]}: {result.get('error') or result}")
        return result

    def mark_dirty(self):
        """Something temporary was put on the device: the next start removes it, if the runner does not first."""
        self.save(dirty=True)

    def cleanup(self):
        result = self.host_job("cleanup")
        self.save(dirty=False)
        return {"files": result.get("removed", 0), "pictures": result.get("photos", 0)}


def _cleaned_on_exit(log):
    """Whether the last runner removed the test pictures and files as it exited."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    found = re.search(r"^ISC-CLEANUP (\{.*\})$", text, re.M)
    return bool(found) and json.loads(found[1]).get("result", {}).get("ok") is True


def _xcodebuild_failure(text):
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    errors = [line for line in lines if re.search(r"error|failed|Unlock|Developer Mode|not trusted|UI Automation", line, re.I)]
    return " | ".join((errors or lines)[-4:])[:800] or "xcodebuild ended"
