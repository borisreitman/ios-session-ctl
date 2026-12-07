"""Recording a screen, together with the history of the commands run meanwhile.

The recorder runs on this computer: `simctl io recordVideo` for a simulator, `devicectl device capture screen-record`
for a device. A watcher, started detached by `record start`, owns it and stops it at the time limit, after a while
without a command, or when `record stop` asks. The history is written as each command finishes. Both files' names begin
with the session ID.
"""

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .common import CtlError, cache_directory, write_private

MAX_SECONDS = 600
TIME_LIMIT = 180
IDLE_SECONDS = 10
MIN_IDLE_SECONDS = 5
SESSION_VARIABLE = "IOS_SESSION_CTL_SESSION"
HIDDEN = "(redacted)"
HEARTBEAT = 2  # seconds between a running command's signs of life


def _for_filename(word):
    return re.sub(r"[^\w.-]", "_", word, flags=re.A)


def session_id(chosen=None, env=None):
    """The ID given, else the one the environment names, else a new one."""
    env = os.environ if env is None else env
    named = chosen if chosen is not None else env.get(SESSION_VARIABLE) or None
    if named is None:
        return os.urandom(4).hex()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", named):
        raise CtlError(f"A session ID is up to 64 letters, digits, '.', '_' and '-', starting with a letter or digit: '{named}'")
    return named


def _timestamp(seconds):
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="milliseconds")


def _append(file, entry):
    """Add one line to a history, in one write, so that commands running at once do not mix their lines."""
    line = f"{json.dumps(entry, ensure_ascii=False)}\n".encode("utf-8", "replace")
    handle = os.open(file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(handle, line)
    finally:
        os.close(handle)


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    return True


class Recording:
    """The one recording a device can have open. It stays open until `stop` has collected it."""

    def __init__(self, target, cache_dir=None):
        self.target = target
        self.folder = Path(cache_dir) if cache_dir else cache_directory()
        self.state_file = self.folder / f"recording-{_for_filename(target.udid)}.json"

    def load(self):
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8")) or None
        except (OSError, ValueError):
            return None

    def _path(self, end):
        return Path(f"{self.state_file}{end}")

    def touch(self):
        """A command is running: the recording is not idle."""
        heartbeat = self._path(".alive")
        with contextlib.suppress(OSError):
            heartbeat.touch()

    def start(self, nickname, session=None, directory=None, time_limit=TIME_LIMIT, idle_timeout=IDLE_SECONDS):
        if not (isinstance(time_limit, int) and 1 <= time_limit <= MAX_SECONDS):
            raise CtlError(f"--time-limit takes whole seconds, from 1 to {MAX_SECONDS}")
        if not (isinstance(idle_timeout, int) and MIN_IDLE_SECONDS <= idle_timeout <= MAX_SECONDS):
            raise CtlError(f"--idle-timeout takes whole seconds, from {MIN_IDLE_SECONDS} to {MAX_SECONDS}")
        session = session_id(session)
        began = time.time()
        stem = f"{session}-{_for_filename(nickname)}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(began))}"
        folder = Path(directory or ".").absolute()
        video, history = folder / f"{stem}.mp4", folder / f"{stem}.commands.jsonl"
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:  # claim the device, against another `start` at the same moment
            os.close(os.open(self.state_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            open_one = self.load()
            if open_one:
                raise CtlError(f"A recording is already open on {nickname} (session {open_one['session']}). Run `record stop` first.") from None
            raise CtlError(f"A recording is being started, or a start was cut off. If it was, delete {self.state_file}") from None
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if video.exists() or history.exists():
                raise CtlError(f"Not overwriting {video if video.exists() else history}")
            for end in (".alive", ".stop", ".ended", ".log"):
                self._path(end).unlink(missing_ok=True)
            self.touch()
            state = {
                "session": session, "video": str(video), "history": str(history), "started": began,
                "timeLimit": time_limit, "idleTimeout": idle_timeout, "recorder": self.target.recorder(video),
            }  # fmt: skip
            write_private(self.state_file, json.dumps(state))
            with open(self._path(".log"), "w") as log:
                watcher = subprocess.Popen(
                    [sys.executable, "-m", "ios_session_ctl.recording", str(self.state_file)],
                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                )  # fmt: skip
            state["watcher"] = watcher.pid
            write_private(self.state_file, json.dumps(state))
            self._confirm_started(watcher, video)
            _append(history, {
                "event": "start", "session": session, "device": self.target.udid, "nickname": nickname,
                "time": _timestamp(began), "video": video.name, "timeLimit": time_limit, "idleTimeout": idle_timeout,
            })  # fmt: skip
        except BaseException:
            state = self.load() or {}
            if state.get("watcher"):
                self._path(".stop").touch()
            self.state_file.unlink(missing_ok=True)
            raise
        return {"recording": True, "session": session, "video": str(video), "commands": str(history),
                "timeLimit": time_limit, "idleTimeout": idle_timeout}  # fmt: skip

    def _confirm_started(self, watcher, video):
        for _ in range(40):
            time.sleep(0.25)
            if watcher.poll() is not None:
                break
            if self._path(".started").exists():
                self._path(".started").unlink()
                return
        log = self._path(".log")
        said = log.read_text(errors="replace").strip()[-400:] if log.exists() else ""
        raise CtlError(f"The recorder did not start{': ' + said if said else ''}")

    def status(self):
        state = self.load()
        if not state:
            return {"recording": False}
        running = _alive(state.get("watcher")) and not self._path(".ended").exists()
        result = {
            "recording": running, "session": state["session"], "video": state["video"], "commands": state["history"],
            "seconds": round(time.time() - state["started"], 1), "timeLimit": state["timeLimit"],
        }  # fmt: skip
        if not running:
            result["note"] = f"The recorder has ended ({self._ended() or 'unknown'}). Run `record stop` to close the recording."
        return result

    def _ended(self):
        ended = self._path(".ended")
        return ended.read_text().strip() if ended.exists() else None

    def annotate(self, text, issued=None):
        if not text.strip():
            raise CtlError("An annotation needs some text")
        state = self.load()
        if not state:
            raise CtlError("No recording on this device. Start one with `record start`.")
        issued = time.time() if issued is None else issued
        ended = self._ended()
        if ended:
            raise CtlError(f"The recording has ended ({ended}); this annotation is not in it. Run `record stop`.")
        self.touch()
        at = round(max(0, issued - state["started"]), 1)
        _append(state["history"], {"event": "annotation", "at": at, "time": _timestamp(issued), "text": text})
        return {"annotated": text, "at": at, "commands": state["history"]}

    def stop(self):
        state = self.load()
        if not state:
            raise CtlError("No recording on this device. Start one with `record start`.")
        self._path(".stop").touch()
        end = time.monotonic() + 30
        while _alive(state.get("watcher")) and time.monotonic() < end:
            time.sleep(0.25)
        ended = self._ended() or "unknown"
        video = Path(state["video"])
        saved = video.exists() and video.stat().st_size > 0
        _append(state["history"], {"event": "stop", "time": _timestamp(time.time()), "ended": ended, "videoSaved": saved})
        for name in ("", ".alive", ".stop", ".ended", ".started"):
            self._path(name).unlink(missing_ok=True)
        with open(state["history"], encoding="utf-8") as history:
            count = sum(json.loads(line)["event"] == "command" for line in history)
        if not saved:
            raise CtlError(f"No video was made; see {self._path('.log')}. The commands are in {state['history']}")
        return {"saved": str(video), "commands": state["history"], "session": state["session"],
                "bytes": video.stat().st_size, "count": count, "ended": ended}  # fmt: skip


def watch(state_file):
    """The watcher: run the recorder, and stop it at the time limit, when idle, or when asked."""
    state = json.loads(Path(state_file).read_text(encoding="utf-8"))

    def path(end):
        return Path(f"{state_file}{end}")

    recorder = subprocess.Popen(state["recorder"], stdin=subprocess.DEVNULL, start_new_session=True)
    video = Path(state["video"])
    # Recording has begun once the recorder has made its file, or has run a moment without failing.
    for _ in range(40):
        if recorder.poll() is not None or video.exists():
            break
        time.sleep(0.25)
    if recorder.poll() is not None:
        path(".ended").write_text("failed")
        sys.exit(1)
    path(".started").touch()
    reason = None
    while recorder.poll() is None:
        now = time.time()
        if path(".stop").exists():
            reason = "stopped"
        elif now - state["started"] >= state["timeLimit"]:
            reason = "time limit"
        else:
            try:
                quiet = now - path(".alive").stat().st_mtime
            except OSError:
                quiet = 0
            if quiet >= state["idleTimeout"]:
                reason = "idle"
        if reason:
            recorder.send_signal(signal.SIGINT)  # both recorders finish their file on it
            try:
                recorder.wait(timeout=20)
            except subprocess.TimeoutExpired:
                recorder.kill()
            break
        time.sleep(0.25)
    path(".ended").write_text(reason or f"the recorder ended ({recorder.returncode})")


class Journal:
    """What one command line did and printed, for the history of a recording open on its device.

    Text that may be a secret is left out: what `type` is given, unless the field is seen not to be a password field;
    and a plugin method's arguments, if it fails or types into anything else. The error and the output of such a command
    are left out too, since they can repeat it.
    """

    def __init__(self, argv):
        self.argv = list(argv)
        self.began = time.time()
        self.driver = None
        self.recording = None
        self.private = []
        self.needs_success = False
        self.output = None
        self._beating = None

    def hide(self, words, needs_success=False):
        self.private = list(words)
        self.needs_success = needs_success

    def watch(self, driver):
        """Note the driver the command uses, and the recording open on its device as it begins. Until `finish`, the
        command keeps that recording from being taken for idle."""
        self.driver = driver
        recording = Recording(driver.target, driver.cache_dir)
        state = recording.load()
        if not state:
            return
        if recording._ended():
            print("The recording has ended; this command is not in it. Run `record stop`.", file=sys.stderr)
            return
        self.recording = state
        stop = threading.Event()

        def beat():
            while not stop.is_set():
                recording.touch()
                stop.wait(HEARTBEAT)

        threading.Thread(target=beat, daemon=True).start()
        self._beating = (stop, recording)

    def finish(self, code, error=None):
        if self._beating:
            stop, recording = self._beating
            stop.set()
            recording.touch()
        if not self.recording:
            return
        plain = self.driver.typed_plain
        harmless = (code == 0 and all(plain)) if self.needs_success else (bool(plain) and all(plain))
        private = set() if harmless else set(self.private)
        entry = {
            "event": "command",
            "at": round(max(0, self.began - self.recording["started"]), 1),
            "time": _timestamp(self.began),
            "argv": [HIDDEN if word in private else word for word in self.argv],
            "exit": code,
            "seconds": round(time.time() - self.began, 1),
        }
        if self.output is not None:
            entry["output"] = HIDDEN if private else self.output
        if error:
            entry["error"] = HIDDEN if private else error
        try:
            _append(self.recording["history"], entry)
        except OSError as err:
            print(f"Not added to the recording's history: {err}", file=sys.stderr)


if __name__ == "__main__":
    watch(sys.argv[1])
