"""Everything done to a simulator or device. The CLI and the plugin API both go through here.

Durations are in seconds.
"""

import base64
import json
import math
import os
import plistlib
import re
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

from .common import CtlError, Locked, cache_directory, run, write_private
from .runner import Stale
from .ui import Pixels, Snapshot, describe_element, expect, is_element, parse_target, ref_of, show_target, signature
from .xcrun import check_bundle_id

SPRINGBOARD = "com.apple.springboard"
# Apps of the system that may be in front, besides those installed by the user.
SYSTEM_APPS = (
    "com.apple.Preferences", "com.apple.mobilesafari", "com.apple.DocumentsApp", "com.apple.mobileslideshow",
    "com.apple.camera", "com.apple.MobileSMS", "com.apple.mobilemail", "com.apple.Maps",
)  # fmt: skip
KEYS = ("home", "enter", "return", "delete", "tab", "escape", "space", "volumeup", "volumedown")
_NAME_RE = re.compile(r"[\w.-]+", re.A)
_TAG_RE = re.compile(r"[\w.-]{1,100}", re.A)


def files_path(subpath):
    """Where a file, or a folder of them, goes in the host app's Documents, given its path there."""
    names = str(subpath).split("/")
    # No name starts with a dot, so none is "..": the path stays inside the folder.
    if not all(_NAME_RE.fullmatch(name) and not name.startswith(".") for name in names):
        raise CtlError(
            f"Bad file path: {subpath or '(none)'} (names of letters, digits, '.', '_' and '-', separated by '/', none starting with '.')"
        )
    return "/".join(names)


def picker_labels(date, now=None):
    """What the photo picker calls a picture of this date, on a device set to English: with a 12-hour clock, and
    with a 24-hour one. The year is left out for this year's pictures. Photos takes a picture the size of the
    device's screen for a screenshot, and calls it one."""
    now = now or datetime.now()
    day = f"{date:%B} {date:%d}" + ("" if date.year == now.year else f", {date.year}")
    twelve = f"{date.hour % 12 or 12}:{date:%M}\u202f{'AM' if date.hour < 12 else 'PM'}"
    return [f"{kind}, {day}, {time}" for kind in ("Photo", "Screenshot") for time in (twelve, f"{date:%H:%M}")]


def remote_origin(tree, inner_id):
    """Where, on the screen, the elements around the one with this id count their frames from: (0, 0), unless they
    are in a system picker hosted in the app (a remote view), which counts from its own origin. On an iPhone the
    Files picker's origin is below the status bar, and its elements report frames as if it were at the top. In the
    app's tree, the host is a view whose child starts again at (0, 0), with the same size. None if no element has
    the id."""

    def frame(node):
        return (list(node.get("frame", [])) + [0, 0, 0, 0])[:4]

    def walk(node, origin):
        if node.get("id") == inner_id:
            return origin
        x, y, w, h = frame(node)
        for child in node.get("children", []):
            cx, cy, cw, ch = frame(child)
            restarts = (cx, cy) == (0, 0) and (x, y) != (0, 0) and (cw, ch) == (w, h)
            found = walk(child, (origin[0] + x, origin[1] + y) if restarts else origin)
            if found is not None:
                return found
        return None

    if not tree:
        return None
    found = walk(tree, (0, 0))
    if found != (0, 0):
        return found
    # When the snapshot from the top misses the remote view, the runner adds it to the root, where it starts at (0, 0).
    # The host's views of its size are still there, empty, at its place on the screen.
    inner = _find(tree, inner_id)
    if inner is None:
        return None
    width, height = frame(inner)[2:]

    def host(node):
        if node is inner:
            return None
        x, y, w, h = frame(node)
        if (x, y) != (0, 0) and abs(w - width) < 1 and abs(h - height) < 1:
            return (x, y)
        for child in node.get("children", []):
            seen = host(child)
            if seen is not None:
                return seen
        return None

    return host(tree) or found


def _find(node, element_id):
    if node.get("id") == element_id:
        return node
    for child in node.get("children", []):
        found = _find(child, element_id)
        if found is not None:
            return found
    return None


def guard_matches(rule, element):
    if rule.get("id") is None and rule.get("text") is None:
        return False
    if rule.get("id") is not None and element.id != rule["id"]:
        return False
    if rule.get("text") is not None:
        wanted = rule["text"].lower()
        if wanted not in (element.label.lower(), element.value.lower()):
            return False
    return True


def _refuse_others(found, only):
    raise CtlError(f"Refused: {found or 'something else'} is on screen, not {' or '.join(only)}. A plugin acts only on its own app.")


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return math.nan


def _listed(value):
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


class Driver:
    def __init__(self, nickname, target, runner, yes=False, guards_for=None, cache_dir=None):
        """
        target      xcrun.Simulator or xcrun.Device
        runner      runner.Runner, which looks at the screen, taps and types
        yes         allow actions that a plugin guards
        guards_for  (bundle id) -> [{"id"?, "text"?, "reason"?}]
        """
        self.nickname = nickname
        self.target = target
        self.runner = runner
        self.yes = yes
        self.guards_for = guards_for or (lambda bundle_id: [])
        self.cache_dir = Path(cache_dir) if cache_dir else cache_directory()
        self.typed_plain = []  # for each `type`: whether its field was seen not to be a password field

    # ---- asking the runner -----------------------------------------------------------------------------------

    def ask(self, op, **params):
        """A request to the runner. If it fails because the device is locked, say that."""
        try:
            return self.runner.ask(op, **params)
        except Stale:
            raise
        except CtlError:
            self.target.require_unlocked()
            raise

    # ---- which app is in front -------------------------------------------------------------------------------

    def _state_file(self):
        return self.cache_dir / f"front-{self.target.udid}.json"

    def _remembered(self):
        try:
            return json.loads(self._state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def remember(self, bundle_id):
        """The app last used here is the first one looked for in front."""
        state = self._remembered()
        if state.get("app") != bundle_id:
            write_private(self._state_file(), json.dumps({**state, "app": bundle_id}))

    def _candidates(self):
        state = self._remembered()
        apps = state.get("apps")
        if not apps or time.time() - state.get("listed", 0) > 300:
            apps = sorted(self.target.user_apps())
            write_private(self._state_file(), json.dumps({**state, "apps": apps, "listed": time.time()}))
        first = [state["app"]] if state.get("app") else []
        return list(dict.fromkeys(first + apps + list(SYSTEM_APPS)))

    def front(self):
        """The bundle id of the app in front: SpringBoard on the home screen."""
        candidates = [a for a in self._candidates() if a != self.runner.host and not a.endswith(".xctrunner")]
        return self.ask("front", apps=candidates)["app"]

    # ---- looking ---------------------------------------------------------------------------------------------

    def status(self):
        details = self.target.details()
        locked = self.target.locked()
        result = {"nickname": self.nickname, **details, "locked": locked}
        if not locked:
            app = self.front()
            result["front"] = app
            result["keyboard"] = bool(self.ask("dump", app=app).get("keyboard"))
        result["runner"] = self.runner.status()
        return result

    def ui(self, app=None):
        """The elements on screen: of `app`, or of the app in front. A system alert's are added."""
        app = app or self.front()
        answer = self.ask("dump", app=app, wait=60)
        if answer.get("state") != "foreground":
            raise CtlError(f"{app} is not in front ({answer.get('state')})")
        return Snapshot.from_answer(answer, app)

    def ref_file(self):
        return self.cache_dir / f"refs-{self.target.udid}.json"

    def snapshot(self, app=None):
        """A snapshot whose refs later commands may use."""
        ui = self.ui(app)
        write_private(self.ref_file(), json.dumps({"app": ui.app, "refs": {e.ref: signature(e) for e in ui.elements}}))
        return ui

    def saved_ref(self, ref):
        try:
            saved = json.loads(self.ref_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise CtlError("No snapshot to take refs from; run `snapshot` first.") from None
        if not saved["refs"].get(ref):
            raise CtlError(f"No {ref} in the last snapshot; run `snapshot` again.")
        return saved["refs"][ref]

    def resolve(self, ui, target):
        """The one element a target means on this snapshot. Stale refs fail on purpose."""
        t = parse_target(target)
        if is_element(t):
            saved, ref = signature(t), ref_of(t)
        elif t.get("ref"):
            saved, ref = self.saved_ref(t["ref"]), t["ref"]
        else:
            return ui.one(target)
        hits = [e for e in ui.elements if signature(e) == saved]
        if not hits:
            raise Stale(f"Stale {ref or 'element'}: the screen changed since it was read. Run `snapshot` again.")
        return next((e for e in hits if e.ref == ref), hits[0])

    # ---- acting ----------------------------------------------------------------------------------------------

    def check_guards(self, ui, point):
        if self.yes:
            return
        under = ui.at(point)
        for app in dict.fromkeys(e.app for e in under):
            for rule in self.guards_for(app):
                if any(e.app == app and guard_matches(rule, e) for e in under):
                    raise CtlError(f"Refused: {rule.get('reason') or 'a plugin guards this control'}. Pass --yes if that is intended.")

    def tappable(self, target, only=None):
        """The element a tap should go to (enabled, not under the keyboard, not guarded) and the snapshot it is in."""
        ui = self.ui(only[0] if only else None)
        element = self.resolve(ui, target)
        if only and element.app not in only:
            _refuse_others(element.app, only)
        if not element.enabled:
            raise CtlError(f"Disabled: {show_target(target)}")
        if ui.under_keyboard(element) and element.app != SPRINGBOARD:
            raise CtlError(f"{show_target(target)} is under the keyboard. Close it first (hide-keyboard), or scroll.")
        self.check_guards(ui, element.center)
        return ui, element

    def _touch(self, act):
        """Do `act` (which looks first), looking again if the screen changed under it, up to three times."""
        for attempt in range(3):
            try:
                return act()
            except Stale:
                if attempt == 2:
                    raise
                time.sleep(0.3)

    def click(self, target, only=None):
        def act():
            ui, element = self.tappable(target, only)
            x, y = element.center
            self.ask("tap", app=element.app, x=x, y=y, expect=expect(element))
            return element

        element = self._touch(act)
        return {"clicked": describe_element(element)}

    def tap(self, x, y, only=None):
        """Tap a point. With `only`, the first of those apps has to be in front."""
        point = [_number(x), _number(y)]
        if not all(math.isfinite(n) and n >= 0 for n in point):
            raise CtlError("tap needs two coordinates, in points")
        if only or not self.yes:
            ui = self.ui(only[0] if only else None)  # an error if that app is not in front
            if not self.yes:
                self.check_guards(ui, point)
        self.ask("tap", x=point[0], y=point[1])
        return {"tapped": point}

    def press(self, *keys, only=None):
        if not keys:
            raise CtlError("press needs a key")
        for key in keys:
            if key.lower() not in KEYS:
                raise CtlError(f"Unknown key '{key}'. Use {', '.join(KEYS)}.")
        app = None
        if any(k.lower() not in ("home", "volumeup", "volumedown") for k in keys):
            app = self.front()
            if only and app not in only:
                _refuse_others(app, only)
        elif only:
            raise CtlError("A plugin acts on its own app; it does not press home or the volume buttons.")
        for key in keys:
            self.ask("press", key=key.lower(), app=app)
        return {"pressed": [k.lower() for k in keys]}

    def type(self, target, text, append=False, submit=False, only=None):
        """Type into a field (replacing its contents unless `append`), or into what has the focus when target is None."""
        self.typed_plain.append(False)
        if target is None:
            app = self.front()
            if only and app not in only:
                _refuse_others(app, only)
            self.ask("type", app=app, text=text, submit=submit, wait=60)
            return {"typed": "(typed)", "verified": None, "submitted": submit}

        def act():
            ui, field = self.tappable(target, only)
            if not field.editable:
                raise CtlError(f"Not a text field: {show_target(target)} is a {field.type}")
            given = {**expect(field), "value": field.value if not field.password else "x"}
            self.ask("type", app=field.app, text=text, field=given, clear=not append, submit=submit, wait=60)
            return field

        field = self._touch(act)
        self.typed_plain[-1] = not field.password
        verified = None
        if not field.password and not submit:
            after = self.ui(field.app)
            now = next((e for e in after.elements if e.type == field.type and e.id == field.id and e.frame[:2] == field.frame[:2]), None)
            if now:
                verified = text in now.value if append else now.value == text
                if not verified:
                    shown, wanted = (json.dumps(v, ensure_ascii=False) for v in (now.value, text))
                    raise CtlError(f"Typed, but the field shows {shown} instead of {wanted}.")
        return {"typed": "(password)" if field.password else text, "verified": verified, "submitted": submit}

    def hide_keyboard(self, only=None):
        """Close the keyboard by a button meant for it, where the app has one."""
        ui = self.ui(only[0] if only else None)
        if not ui.keyboard:
            return {"hidden": False}
        top = ui.keyboard[1]
        buttons = [e for e in ui.elements if e.type == "button" and e.label in ("Done", "Hide keyboard", "Dismiss") and e.center[1] >= top - 60]
        if not buttons:
            raise CtlError("The keyboard has no button to close it. Press enter if that is harmless here, or tap elsewhere.")
        self.ask("tap", app=buttons[0].app, x=buttons[0].center[0], y=buttons[0].center[1], expect=expect(buttons[0]))
        return {"hidden": True}

    def swipe(self, x1=None, y1=None, x2=None, y2=None, ms=300):
        numbers = [_number(v) for v in (x1, y1, x2, y2, ms)]
        if not all(math.isfinite(n) and n >= 0 for n in numbers):
            raise CtlError("swipe needs x1 y1 x2 y2 [milliseconds]")
        self.ask("swipe", x1=numbers[0], y1=numbers[1], x2=numbers[2], y2=numbers[3], seconds=numbers[4] / 1000)
        return {"swiped": numbers}

    def scroll(self, direction="down", target=None, only=None):
        """`down` brings content further down into view. Scrolls the largest scrollable area unless told which."""
        if direction not in ("up", "down", "left", "right"):
            raise CtlError("scroll takes up, down, left or right")
        ui = self.ui(only[0] if only else None)
        if target:
            box = self.resolve(ui, target)
        else:
            scrollable = [e for e in ui.elements if e.type in ("scrollView", "collectionView", "table", "webView")]
            box = max(scrollable or ui.all, key=lambda e: e.frame[2] * e.frame[3], default=None)
        if not box:
            raise CtlError("Nothing on screen to scroll")
        if only and box.app not in only:
            _refuse_others(box.app, only)
        x, y, w, h = box.frame
        # Within what shows of it, away from the edges, which may start system gestures.
        top, bottom = max(y, 60), min(y + h, (ui.keyboard[1] if ui.keyboard else 10000) - 40)
        cx, cy = x + w / 2, (top + bottom) / 2
        dx, dy = w * 0.3, (bottom - top) * 0.3
        path = {
            "down": (cx, cy + dy, cx, cy - dy), "up": (cx, cy - dy, cx, cy + dy),
            "right": (cx + dx, cy, cx - dx, cy), "left": (cx - dx, cy, cx + dx, cy),
        }[direction]  # fmt: skip
        self.swipe(*path, 300)
        return {"scrolled": direction, "in": box.id or box.type}

    # ---- waiting ---------------------------------------------------------------------------------------------

    def wait_for(self, fn, timeout=30, interval=0.3, what="condition"):
        """Poll until `fn` returns something truthy; its errors count as "not yet", except that the device is locked."""
        end = time.monotonic() + timeout
        while True:
            try:
                value = fn()
                if value:
                    return value
                last = None
            except Locked:
                raise
            except Exception as err:
                last = str(err)
            if time.monotonic() >= end:
                self.target.require_unlocked()  # say so, if that is why
                detail = f" (last error: {last})" if last else ""
                raise CtlError(f"Timed out after {timeout:g} s waiting for {what}{detail}", exit_code=124)
            time.sleep(interval)

    def wait(self, text=None, id=None, gone=False, app=None, timeout=30, interval=0.3):
        """All criteria hold in one look; with `gone`, none of them does. Each takes a string or a list."""
        text, ids = _listed(text), _listed(id)
        if not (text or ids):
            raise CtlError("wait: give at least one --text or --id")
        what = ", ".join([f'text "{v}"' for v in text] + [f"id {v}" for v in ids]) + (" to be gone" if gone else "")
        start = time.monotonic()

        def look():
            ui = self.ui(app)
            found = [ui.contains_text(v) for v in text] + [ui.has({"id": v}) for v in ids]
            return not any(found) if gone else all(found)

        self.wait_for(look, timeout=timeout, interval=interval, what=what)
        return {"gone" if gone else "found": True, "seconds": round(time.monotonic() - start, 1)}

    # ---- the screen, logs ------------------------------------------------------------------------------------

    def screenshot(self, path=None):
        path = path or f"screenshot-{int(time.time() * 1000)}.png"
        target = Path(path).absolute()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.target.screenshot(target)
        return {"saved": str(path), "bytes": target.stat().st_size}

    def pixels(self, app=None):
        """The colors on screen, from a screenshot, looked up by points: `rgb(x, y)`, `width`, `height`, `scale`."""
        screen = self.ui(app).all[0].frame  # the application spans the screen
        with tempfile.TemporaryDirectory() as folder:
            png, bmp = Path(folder) / "screen.png", Path(folder) / "screen.bmp"
            self.target.screenshot(png)
            run(["sips", "-s", "format", "bmp", str(png), "--out", str(bmp)], timeout=30)
            return Pixels.from_bmp(bmp.read_bytes(), screen[2])

    def log_mark(self):
        """The time, in the form `logs --since` takes."""
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def logs(self, grep=None, since=None, app=None, subsystem=None, category=None, limit=500):
        """A simulator's log, or on a device the log an app's probe keeps (see Sources/ISCProbe)."""
        if since and not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", since):
            raise CtlError("--since takes a time from `logs mark`, like '2026-12-06 14:03:12'")
        if self.target.is_simulator:
            lines = self._simulator_log(since, app, subsystem, category)
        else:
            lines = self._probe_log(since, app, subsystem, category)
        if grep:
            pattern = re.fullmatch(r"/(.*)/", grep)
            if pattern:
                try:
                    wanted = re.compile(pattern[1], re.I)
                except re.error as err:
                    raise CtlError(f"--grep: bad regular expression: {err}") from None
                lines = [line for line in lines if wanted.search(line)]
            else:
                lines = [line for line in lines if grep in line]
        return {"total": len(lines), "lines": lines[-int(limit):]}

    def _simulator_log(self, since, app, subsystem, category):
        clauses = []
        if app:
            executable = self._executable(app)
            clauses.append(f'process == "{executable}"')
        if subsystem:
            clauses.append(f'subsystem == "{subsystem}"')
        if category:
            clauses.append(f'category == "{category}"')
        for value in clauses:
            if re.search(r'[\\"]', value.split("==", 1)[1].strip()[1:-1]):
                raise CtlError("logs: a name may not hold quotes or backslashes")
        out = run(self.target.log_command(since, " AND ".join(clauses) or None), timeout=120)
        return [line for line in out.split("\n")[1:] if line.strip()]  # the first is a header

    def _probe_log(self, since, app, subsystem, category):
        """On a device, macOS lets only root read the log: the app's probe keeps a copy of its own."""
        app = app or self._probed_app()
        current = self._probe_file(app, "log.jsonl")
        if current is None:
            self.probe_info(app)  # says why there is none
            return []
        start = datetime.strptime(since, "%Y-%m-%d %H:%M:%S").timestamp() if since else None
        lines = []
        for text in (self._probe_file(app, "log.1.jsonl") or "", current):
            for raw in text.splitlines():
                try:
                    record = json.loads(raw)
                    t = float(record["t"])
                except (ValueError, KeyError, TypeError):
                    continue  # a line cut short as the file was copied
                if start is not None and t < start:
                    continue
                if subsystem and record.get("subsystem") != subsystem:
                    continue
                if category and record.get("category") != category:
                    continue
                lines.append((t, probe_log_line(record)))
        # The probe copies os_log entries a moment after they are logged, and so after later printed lines.
        return [line for _, line in sorted(lines, key=lambda pair: pair[0])]

    def _executable(self, bundle_id):
        app = self.target.apps().get(check_bundle_id(bundle_id))
        if not app:
            raise CtlError(f"{bundle_id} is not installed")
        return app.get("CFBundleExecutable") or bundle_id.rpartition(".")[2]

    # ---- apps ------------------------------------------------------------------------------------------------

    def app_info(self, bundle_id):
        info = self.target.app_info(bundle_id)
        if info.get("installed"):
            try:
                info["state"] = self.ask("state", app=bundle_id)["state"]
            except CtlError:
                pass
        return info

    def launch(self, bundle_id, arguments=None):
        """Bring the app to the front, starting it if it is not running. With arguments, it is started afresh."""
        check_bundle_id(bundle_id)
        if not self.target.app_info(bundle_id).get("installed"):
            raise CtlError(f"{bundle_id} is not installed")
        if arguments:
            answer = self.ask("launch", app=bundle_id, arguments=list(arguments), wait=90)
        else:
            answer = self.ask("activate", app=bundle_id, wait=90)
        self.remember(bundle_id)
        if answer.get("state") != "foreground":
            raise CtlError(f"{bundle_id} did not come to the front ({answer.get('state')})")
        return {"launched": bundle_id}

    def stop(self, bundle_id):
        self.ask("terminate", app=check_bundle_id(bundle_id), wait=60)
        return {"stopped": bundle_id}

    def restart(self, bundle_id):
        self.stop(bundle_id)
        return self.launch(bundle_id)

    def install(self, path):
        """Install an app (.app or .ipa), replacing the one installed and keeping its data."""
        source = Path(path)
        if not source.exists():
            raise CtlError(f"No such file: {path}")
        self.target.install(source)
        return {"installed": str(path)}

    # ---- pictures and files ----------------------------------------------------------------------------------

    def _host_put(self, source, path):
        self.runner.mark_dirty()
        self.ask("dirty")
        self.target.put_file(self.runner.host, source, path)

    def add_picture(self, file, tag="cli", ahead=0):
        """Add a picture on this computer to the device's photo library, dated now and `ahead` seconds. Returns its `date`,
        a datetime in this computer's time zone. It is temporary: the runner removes it, when it starts or exits."""
        source = Path(file)
        if not source.is_file():
            raise CtlError(f"No such file: {file}")
        if not _TAG_RE.fullmatch(tag):
            raise CtlError(f"Bad tag: {tag}")
        name = f"{os.urandom(4).hex()}-{source.name}" if _NAME_RE.fullmatch(source.name) else f"{os.urandom(4).hex()}{source.suffix}"
        date = int(self.target.now() + ahead) // 60 * 60  # the picker shows it to the minute
        self._host_put(source, f"Library/Caches/isc-inbox/{name}")
        result = self.runner.host_job("add-photo", "-isc-file", name, "-isc-date", str(date), "-isc-tag", tag)
        return {"date": datetime.fromtimestamp(date), "tag": tag, "id": result.get("id")}

    def remove_pictures(self, tag=None):
        """Delete the pictures this tool added, with that tag, or all. The system asks; the runner confirms."""
        args = ["remove-photos"] + (["-isc-tag", tag] if tag else [])
        result = self.runner.host_job(*args)
        return {"removed": result.get("removed", 0)}

    def add_file(self, file, subpath):
        """Copy a file on this computer, such as a PDF, to the host app's Documents, as `subpath` (folders and file
        name), where the Files picker finds it under On My iPhone > Session Ctl. The name gets a random ending,
        `report-3f9a2c1d.pdf` for `report.pdf`, so that no other file has it. Temporary, like pictures."""
        source = Path(file)
        if not source.is_file():
            raise CtlError(f"No such file: {file}")
        folder, _, name = files_path(subpath).rpartition("/")
        given = PurePosixPath(name)
        name = f"{given.stem}-{os.urandom(4).hex()}{given.suffix}"
        path = f"{folder}/{name}" if folder else name
        self._host_put(source, f"Documents/{path}")
        return {"path": path, "name": name}

    def remove_files(self, subpath=None):
        """Delete a file `add_file` added, or a folder of them, or all."""
        args = ["remove-files"] + (["-isc-path", files_path(subpath)] if subpath else [])
        result = self.runner.host_job(*args)
        return {"removed": result.get("removed", 0)}

    def _query(self, app, **criteria):
        return self.ask("query", app=app, wait=30, **criteria).get("elements", [])

    def _tap_found(self, app, element):
        x, y, w, h = element["frame"]
        self.ask("tap", app=app, x=x + w / 2, y=y + h / 2)

    def _cancel(self, app, origin=None):
        """Close a system picker, if it is still open. With the `origin` of a remote picker, such as the Files
        picker, press its own Cancel at the top, whose frame counts from that origin: a search bar's Cancel may come
        first."""
        found = self._query(app, label="Cancel")
        buttons = sorted((e for e in found if e.get("type") == "button"), key=lambda e: e["frame"][1])
        if origin is not None and buttons:
            x, y, w, h = buttons[0]["frame"]
            found = [{**buttons[0], "frame": [x + origin[0], y + origin[1], w, h]}]
        for found in found[:1]:
            try:
                self._tap_found(app, found)
            except CtlError:
                pass

    def pick_picture(self, date, app, timeout=20):
        """In the photo picker, which `app` has just opened, pick the picture of this date, such as the one `add_picture`
        gave, and wait until the picker has closed. If several pictures have the label, or none within `timeout` seconds,
        none is picked, and the picker is closed. The device needs English."""
        labels = picker_labels(date)

        def found():
            hits = [e for e in self._query(app, type="image", contains=labels[0].split(", ", 1)[1].split(",")[0])
                    if e.get("label") in labels]
            return hits or None

        try:
            hits = self.wait_for(found, timeout=timeout, interval=1, what=f"{labels[0]!r} in the photo picker")
            if len(hits) > 1:
                raise CtlError(f"Several pictures are labelled {hits[0]['label']!r}, so none was picked")
            self._tap_found(app, hits[0])
            picked = hits[0]["label"]
        except Exception:
            self._cancel(app)
            raise

        def closed():
            if not self._query(app, id="photosView_content_scroll_view"):
                return True
            for button in self._query(app, type="button", label="Add"):
                self._tap_found(app, button)

        self.wait_for(closed, timeout=15, interval=1, what="the photo picker to close")
        return {"picked": picked}

    def pick_file(self, name, app, timeout=20):
        """In the Files picker, which `app` has just opened, pick the file `add_file` added under this name, by
        searching for it, and wait until the picker has closed. If several files shown have the name, or none within
        `timeout` seconds, none is picked, and the picker is closed. The device needs English."""
        if not _NAME_RE.fullmatch(name) or name.startswith("."):
            raise CtlError(f"Bad file name: {name}; pass the name `add_file` returned")
        stem, ext = PurePosixPath(name).stem, PurePosixPath(name).suffix.lstrip(".")
        shown = f"{stem}, {ext}" if ext else stem

        origin, before = (0, 0), None

        def on_screen(found):
            x, y, w, h = found["frame"]
            return {**found, "frame": [x + origin[0], y + origin[1], w, h]}

        def field():
            # Only once it stays where it is: the picker slides in.
            nonlocal origin, before
            fields = self._query(app, type="searchField")
            if not fields:
                return None
            origin = remote_origin(self.ask("dump", app=app, wait=60).get("tree"), "Browse View (Picker)") or (0, 0)
            seen = (origin, fields[0]["frame"])
            settled, before = seen == before, seen
            return on_screen(fields[0]) if settled else None

        def hits():
            cells = [on_screen(e) for e in self._query(app, type="cell", contains=stem) if e.get("id") == shown or (e.get("label") or "").startswith(f"{shown},")]
            return cells or None

        try:
            search = self.wait_for(field, timeout=timeout, interval=1, what="the Files picker's search field")
            given = {**{k: search.get(k, "") for k in ("type", "id", "label")}, "frame": search["frame"], "value": search.get("value", "")}
            for attempt in range(3):
                try:
                    self.ask("type", app=app, text=stem, field=given, clear=True, check=False, wait=60)
                    break
                except CtlError as err:
                    # Just after the picker shows, its search field may not take the focus yet.
                    if attempt == 2 or "no keyboard" not in str(err):
                        raise
                    time.sleep(1)
            cells = self.wait_for(hits, timeout=timeout, interval=1, what=f"a file named {name!r} in the Files picker")
            if len(cells) > 1:
                raise CtlError(f"Several files are named {name!r}, so none was picked")
            self._tap_found(app, cells[0])
        except Exception:
            self._cancel(app, origin)
            raise
        self.wait_for(lambda: not self._query(app, id="Browse View (Picker)"), timeout=15, interval=1, what="the Files picker to close")
        return {"picked": name}

    # ---- an app's own files (an app built by its developer) --------------------------------------------------

    def list_files(self, bundle_id, directory="."):
        if not re.fullmatch(r"[\w./ -]+", directory, re.A) or ".." in directory.split("/") or directory.startswith("/"):
            raise CtlError(f"Bad directory: {directory}")
        return self.target.list_files(check_bundle_id(bundle_id), directory)

    def prefs(self, bundle_id, keys, file=None):
        """Chosen keys of the app's preferences (UserDefaults), Library/Preferences/<bundle id>.plist. Only the keys
        asked for are kept."""
        if not isinstance(keys, (list, tuple)) or not keys:
            raise CtlError("Name the preference keys to read")
        name = file or check_bundle_id(bundle_id)
        if not _NAME_RE.fullmatch(name):
            raise CtlError(f"Bad preferences file name: {name}")
        data = self.target.read_prefs(check_bundle_id(bundle_id), name)
        if not data:
            return {}
        try:
            values = plistlib.loads(data)
        except Exception as err:
            raise CtlError(f"Cannot read the preferences of {bundle_id}: {err}") from None
        return {k: _plain(values[k]) for k in keys if k in values}

    # ---- the probe: ISCProbe, built into a debug build of the app (see Sources/ISCProbe) -------------------------------

    def _probed_app(self):
        """The app in front, for probe commands not told which: they need the runner only to find it."""
        self.runner.require()
        app = self.front()
        if app == SPRINGBOARD or app in SYSTEM_APPS:
            raise CtlError("No app of yours is in front. Name the one with the probe: --app <bundle id>")
        return app

    def _probe_file(self, bundle_id, name):
        """The text of one of the probe's files in the app's container, or None if there is none."""
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / "copy"
            try:
                self.target.get_file(check_bundle_id(bundle_id), f"{PROBE_DIR}/{name}", copy)
            except CtlError:
                return None
            return copy.read_text(encoding="utf-8", errors="replace") if copy.exists() else None

    def _probe_json(self, bundle_id, name):
        text = self._probe_file(bundle_id, name)
        if text is None:
            return None
        try:
            return json.loads(text)
        except ValueError as err:
            raise CtlError(f"The probe's {name} in {bundle_id} is unreadable: {err}") from None

    def probe_info(self, bundle_id=None):
        """That the app has the probe: its version, process id, start time and the handlers it registered."""
        bundle_id = bundle_id or self._probed_app()
        info = self._probe_json(bundle_id, "probe.json")
        if info is None:
            raise CtlError(
                f"{bundle_id} has no probe, or it has not run since it was installed. Build the app in debug with "
                "ISCProbe, call ISCProbe.start(), and launch it: see the README, The probe."
            )
        return {"app": bundle_id, **info, "started": datetime.fromtimestamp(info["started"]) if "started" in info else None}

    def probe_state(self, bundle_id=None, keys=None):
        """The values the app published with ISCProbe.set: all, or those named."""
        bundle_id = bundle_id or self._probed_app()
        state = self._probe_json(bundle_id, "state.json")
        if state is None:
            self.probe_info(bundle_id)  # says why
            return {}
        values = state.get("values", {})
        return {k: values[k] for k in keys if k in values} if keys else values

    def probe_call(self, bundle_id, name, arguments=None, timeout=10):
        """Ask the app's handler `name`, which it registered with ISCProbe.handle, and return its answer. The app has
        to be running in front: iOS suspends apps in the background."""
        bundle_id = bundle_id or self._probed_app()
        if not _CALL_RE.fullmatch(name or ""):
            raise CtlError(f"Bad handler name: {name or '(none)'}")
        call = os.urandom(8).hex()
        try:
            body = json.dumps({"id": call, "name": name, "arguments": dict(arguments or {})}, ensure_ascii=False)
        except (TypeError, ValueError) as err:
            raise CtlError(f"probe call {name}: the arguments must be what JSON can hold: {err}") from None
        handlers = self.probe_info(bundle_id).get("handlers", [])
        if name not in handlers:
            raise CtlError(f"{bundle_id} has no probe handler '{name}'. It registered: {', '.join(handlers) or 'none'}")
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / "request.json"
            request.write_text(body, encoding="utf-8")
            self.target.put_file(bundle_id, request, f"{PROBE_DIR}/requests/{call}.json")
        answer = self.wait_for(
            lambda: self._probe_json(bundle_id, f"answers/{call}.json"), timeout=timeout, interval=0.3,
            what=f"{bundle_id} to answer '{name}' (it must be running in front)",
        )  # fmt: skip
        if "error" in answer:
            raise CtlError(f"probe call {name}: {answer['error']}")
        return answer.get("result")

    def probe_pull(self, bundle_id, name, destination):
        """Copy the file `name`, which a handler of the app wrote in ISCProbe.files, to `destination` on this computer
        (a file, or a folder to put it in), then have the app remove it. The app has to be running in front."""
        bundle_id = bundle_id or self._probed_app()
        if not re.fullmatch(r"[\w][\w.-]*", name or "", re.A):
            raise CtlError(f"Bad file name: {name or '(none)'}")
        target = Path(destination).expanduser()
        if target.is_dir():
            target = target / name
        if not target.parent.is_dir():
            raise CtlError(f"No such folder: {target.parent}")
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / name
            try:
                self.target.get_file(bundle_id, f"{PROBE_DIR}/files/{name}", copy)
            except CtlError:
                copy.unlink(missing_ok=True)
            if not copy.is_file():
                raise CtlError(f"No file {name} in the probe's files of {bundle_id}")
            shutil.copyfile(copy, target)
        self.probe_call(bundle_id, "probe.remove-files", {"names": [name]})
        return {"pulled": str(target.resolve()), "bytes": target.stat().st_size}


PROBE_DIR = "Library/Caches/ios-session-ctl"
_CALL_RE = re.compile(r"[A-Za-z][\w.-]{0,63}", re.A)


def probe_log_line(record):
    """A line of the probe's log, as `log show --style compact` writes one."""
    when = datetime.fromtimestamp(float(record["t"])).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    level = str(record.get("level") or "")[:1].upper() or "-"
    if record.get("source") == "log":
        where = f"[{record.get('subsystem', '')}:{record.get('category', '')}]"
    else:
        where = f"[{record.get('source', '?')}]"
    return f"{when} {level} {record.get('pid', '?')} {where} {record.get('message', '')}"


def _plain(value):
    """A property list value, as JSON holds it."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return base64.b64encode(value).decode()
    return value

