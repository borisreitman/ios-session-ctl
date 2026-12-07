"""ios-session-ctl: drive an app on an iOS simulator or a connected iPhone, through a resident XCUITest runner.

CLI --TCP--> runner (XCUITest, on the simulator or device)      app plugins (<name>.py) run here, on the computer
"""

import json
import math
import os
import sys
import traceback
from datetime import datetime

from .common import CtlError, load_config, save_config
from .devices import Devices, check_team
from .driver import Driver
from .plugins import Plugins, add_plugin_dir, remove_plugin_dir, set_plugin_bundle
from .recording import Journal, Recording
from .runner import Runner
from .ui import Element, describe_element
from .xcodeproj import probe_package
from .xcrun import list_targets, target_for

USAGE = """Drive an app on an iOS simulator or a connected iPhone, from the shell.

  ios-session-ctl devices                     booted simulators and connected devices, with their nicknames
  ios-session-ctl register-device <nickname> [<udid>] [--port <number>] [--team <team ID>]
        required once for each simulator or device. Without a udid: the one booted or connected. For one registered
        already, this renames it, or changes its port or team. A device needs a development team to sign the runner.
  ios-session-ctl registered-devices          every one registered, and whether it is available
  ios-session-ctl config [team <ID> | bundle-prefix <prefix> | --reset <key>]
        defaults for every device: the team that signs the runner, and what the runner's bundle ids begin with
  ios-session-ctl runner status | install | upgrade [--force] | start [--idle <minutes>] | stop
        the UI test that stays running on the device and looks, taps and types. Required: run `runner install`
        once for each device. Commands start it again if it is down (it exits after 10 idle minutes).
  ios-session-ctl status                      model, iOS version, lock, the app in front, keyboard, runner
  ios-session-ctl snapshot [--text]           elements on screen with refs e1, e2, ...
  ios-session-ctl find <target>               matching elements
  ios-session-ctl text                        the visible texts
  ios-session-ctl click <target>
  ios-session-ctl type <target> <text> [--append] [--submit]
  ios-session-ctl type --focused <text> [--submit]
  ios-session-ctl press <key>...              home, enter, delete, tab, escape, space, volumeup, volumedown
  ios-session-ctl hide-keyboard               press the keyboard's Done button, where there is one
  ios-session-ctl scroll [down|up|left|right] [--in <target>]
  ios-session-ctl tap <x> <y>                 in points, as snapshot gives them
  ios-session-ctl swipe <x1> <y1> <x2> <y2> [ms]
  ios-session-ctl wait <criteria> [--gone] [--timeout s] [--interval ms]
        criteria (repeatable, all must hold): --text S (part of a text), --id ID. Exit code 124 on timeout.
  ios-session-ctl screenshot [path]
  ios-session-ctl record start [--session <id>] [--dir <folder>] [--time-limit <seconds>] [--idle-timeout <seconds>]
  ios-session-ctl record stop | status
        a video of the screen, and a JSON Lines file of the commands run on that device meanwhile, each with what
        it printed. Both are named <session id>-<nickname>-<time>, in the folder given or this one. At most 180 s
        unless --time-limit says otherwise (up to 600); stopped after 10 s without a command (--idle-timeout).
  ios-session-ctl recording-annotation <text>  a note in the history of the open recording
  ios-session-ctl logs [--app B] [--subsystem S] [--category C] [--grep S|/regex/] [--since MARK] [--limit N] [--text]
  ios-session-ctl logs mark                   the time, to pass to --since later
        a simulator's log; on a device, the log the app's probe keeps (a debug build with ISCProbe)
  ios-session-ctl probe                       whether the app has the probe, and the handlers it registered
  ios-session-ctl probe state [<key>...]      the values the app published with ISCProbe.set
  ios-session-ctl probe call <name> [<key>=<value>...] [--timeout s]
        ask a handler the app registered with ISCProbe.handle. A value is read as JSON if it can be (3, true,
        [1,2]), else taken as text. The app has to be running in front.
  ios-session-ctl probe pull <name> <file or folder>
        copy a file a handler wrote in ISCProbe.files to this computer, then remove it from the app
  ios-session-ctl probe-package add | remove | status <app.xcodeproj> [--target <name>] [--debug <configuration>]...
                                [--branch <branch> | --version <version>]
        put ISCProbe into an app's Xcode project, or take it out: the package (this repository, branch main unless
        told), linked into the app target, and left out of the link in every configuration but Debug (or those given
        with --debug), so that Release builds hold none of it. remove takes it out of every target, and its pin.
  ios-session-ctl app <bundle id>             installed version, state, process id
  ios-session-ctl launch <bundle id> [-- <arguments>...]   bring it to the front; with arguments, start it afresh
  ios-session-ctl stop | restart <bundle id>
  ios-session-ctl install <app>               a .app built for this simulator or device, or an .ipa
  ios-session-ctl add-picture <file> [--tag <tag>] [--ahead <seconds>]
  ios-session-ctl remove-pictures [<tag>]
        add a picture on this computer to the photo library, dated now (and --ahead seconds), or delete those this
        tool added. They are temporary: the runner removes them when it starts and when it exits.
  ios-session-ctl add-file <file> <subpath>
  ios-session-ctl remove-files [<subpath>]
        the same for any file, such as a PDF: it goes where the Files picker finds it, under On My iPhone >
        Session Ctl, as <subpath>. Its name gets a random ending (report-3f9a2c1d.pdf); the answer says which.
  ios-session-ctl plugin.<name> [method] [args...]
  ios-session-ctl plugin-list
  ios-session-ctl plugin-path [list | add <dir> | remove <dir>]
  ios-session-ctl plugin-bundle <name> [<bundle id> | --reset]
        show or save which build of its app a plugin drives (a developer's own bundle id, say)

Devices are defined like ssh hosts, in ~/.config/ios-session-ctl/devices.json:
  {"sim": {"udid": "8DE2...", "kind": "simulator", "port": 8790}}

<target>  a ref from the last snapshot (e4), or an accessibility identifier, or the exact label, value or
          placeholder. id:<id> and text:<text> say which. Several matches are refused.

Options, anywhere before a "--":
  -d, --device <name>           which one, when several are available: its nickname, udid or name
                                (also $IOS_SESSION_CTL_DEVICE)
  --app <bundle id>             the app to look at, instead of the one in front; for a plugin, the build of its app
  --plugin-dir <dir>            look for plugins here first (repeatable; also $IOS_SESSION_CTL_PLUGINS)
  --yes                         do what a plugin guards (erase data, buy, ...)

Commands that look at or touch the screen fail if the device is locked.

Output is JSON on stdout; errors are {"error": ...} with a non-zero exit status."""


def _encode(value):
    if isinstance(value, Element):
        return describe_element(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} cannot be printed as JSON")


def out(value):
    print(json.dumps(value, indent=2, ensure_ascii=False, default=_encode))


def _as_printed(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=_encode))


def parse_global(argv):
    """Take the options every command shares; the rest is the command's own. After "--", nothing is taken."""
    options = {"device": None, "app": None, "plugin_dirs": [], "yes": False}
    rest = []
    args = iter(argv)
    for arg in args:
        if arg == "--":
            rest.append(arg)
            rest.extend(args)
        elif arg == "--yes":
            options["yes"] = True
        elif arg in ("-d", "--device", "--plugin-dir", "--app"):
            value = next(args, None)
            if not value:
                raise CtlError(f"{arg} needs a value")
            if arg == "--plugin-dir":
                options["plugin_dirs"].append(value)
            else:
                options["app" if arg == "--app" else "device"] = value
        else:
            rest.append(arg)
    return options, rest


def parse_options(args, spec, command):
    """Parse a command's own options. spec: {"--name": "flag" | "value" | "list"}"""
    options = {}
    positional = []
    rest = iter(args)
    for arg in rest:
        if arg == "--":
            positional.extend(rest)
            break
        kind = spec.get(arg)
        if not kind:
            if arg.startswith("--"):
                raise CtlError(f"{command}: unknown option {arg}")
            positional.append(arg)
            continue
        key = arg[2:]
        if kind == "flag":
            options[key] = True
            continue
        value = next(rest, None)
        if value is None:
            raise CtlError(f"{command}: {arg} needs a value")
        if kind == "list":
            options.setdefault(key, []).append(value)
        else:
            options[key] = value
    return options, positional


def _number(value, name, fallback=None):
    if value is None:
        return fallback
    try:
        n = float(value)
    except ValueError:
        n = math.nan
    if not math.isfinite(n) or n < 0:
        raise CtlError(f"--{name} takes a non-negative number, got '{value}'")
    return int(n) if n.is_integer() else n


def _required(value, usage):
    if not value:
        raise CtlError(f"usage: {usage}")
    return value


def _first(args):
    return args[0] if args else None


def probe_arguments(pairs):
    """`key=value` pairs for a probe call. A value is read as JSON if it can be, else taken as text."""
    arguments = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise CtlError(f"probe call: arguments are <key>=<value>, got '{pair}'")
        try:
            arguments[key] = json.loads(value)
        except ValueError:
            arguments[key] = value
    return arguments


def register_device(args):
    usage = "register-device <nickname> [<udid>] [--port <number>] [--team <team ID>]"
    options, positional = parse_options(args, {"--port": "value", "--team": "value"}, "register-device")
    if len(positional) not in (1, 2):
        raise CtlError(f"usage: {usage}")
    available = list_targets()
    registry = Devices()
    nickname = positional[0]
    if len(positional) == 2:
        wanted = positional[1]
        found = [t for t in available if wanted in (t["udid"], t["name"])]
        if len(found) > 1:
            raise CtlError(f"Several are named '{wanted}'; give the udid")
        udid = found[0]["udid"] if found else wanted
        kind = found[0]["kind"] if found else registry.load().get(nickname, {}).get("kind")
        if not kind:
            raise CtlError(f"No booted simulator or connected device {wanted}; boot or connect it first")
    elif nickname in registry.load():
        udid, kind = registry.load()[nickname]["udid"], registry.load()[nickname]["kind"]
    elif len(available) == 1:
        udid, kind = available[0]["udid"], available[0]["kind"]
    else:
        listed = ", ".join(f"{t['name']} {t['udid']}" for t in available) or "(none)"
        raise CtlError(f"usage: {usage}. The udid can be left out only when one is booted or connected. Available: {listed}")
    port = _number(options.get("port"), "port")
    before, device = registry.register(nickname, udid, kind, port=port, team=options.get("team"))
    return {
        "registered": nickname, **device, "available": any(t["udid"] == udid for t in available),
        **({"renamedFrom": before} if before and before != nickname else {}),
    }


def registered_devices():
    available = {t["udid"]: t for t in list_targets()}
    rows = []
    for name, device in Devices().load().items():
        found = available.get(device["udid"])
        rows.append({"nickname": name, **device, "available": bool(found) and found["state"] in ("booted", "connected"),
                     **({"name": found["name"], "os": found["os"]} if found else {})})  # fmt: skip
    return rows


def choose_device(wanted):
    """(nickname, entry) of the registered simulator or device to use. It never guesses between several."""
    registry = Devices().load()
    wanted = wanted or os.environ.get("IOS_SESSION_CTL_DEVICE")
    if wanted:
        if wanted in registry:
            return wanted, registry[wanted]
        by_udid = [(n, d) for n, d in registry.items() if d["udid"] == wanted]
        if by_udid:
            return by_udid[0]
        named = [t["udid"] for t in list_targets() if t["name"] == wanted]
        matches = [(n, d) for n, d in registry.items() if d["udid"] in named]
        if len(matches) == 1:
            return matches[0]
        if named:
            raise CtlError(f"'{wanted}' is not registered. Run `ios-session-ctl register-device <nickname> {named[0]}`.")
        raise CtlError(f"No device '{wanted}'. See `ios-session-ctl registered-devices`.")
    available = {t["udid"] for t in list_targets() if t["state"] in ("booted", "connected")}
    usable = [(n, d) for n, d in registry.items() if d["udid"] in available]
    if len(usable) == 1:
        return usable[0]
    if not usable:
        if not registry:
            raise CtlError("No device is registered. Run `ios-session-ctl devices`, then `register-device <nickname> <udid>`.")
        raise CtlError("None of the registered devices is booted or connected. See `ios-session-ctl registered-devices`.")
    raise CtlError(f"Several are available ({', '.join(n for n, _ in usable)}); name one with -d <nickname>.")


def config_command(args):
    config = load_config()
    keys = {"team": "team", "bundle-prefix": "bundlePrefix"}
    if not args:
        return {k: config.get(v) for k, v in keys.items()}
    if args[0] == "--reset" and len(args) == 2 and args[1] in keys:
        config.pop(keys[args[1]], None)
    elif len(args) == 2 and args[0] in keys:
        value = check_team(args[1]) if args[0] == "team" else args[1]
        if args[0] == "bundle-prefix" and not all(part.isascii() and (part.replace("-", "").isalnum()) for part in value.split(".")):
            raise CtlError(f"Not a bundle id prefix: {value}")
        config[keys[args[0]]] = value
    else:
        raise CtlError("usage: config [team <ID> | bundle-prefix <prefix> | --reset team|bundle-prefix]")
    save_config(config)
    return {k: config.get(v) for k, v in keys.items()}


def _run(argv, journal):
    def show(value):
        journal.output = _as_printed(value)
        out(value)

    def show_lines(items):
        journal.output = list(items)
        for line in journal.output:
            print(line)

    shared, rest = parse_global(argv)
    command = _first(rest)
    args = rest[1:]
    if command in (None, "", "help", "--help", "-h"):
        print(USAGE)
        return 0 if command else 1
    app = shared["app"]
    plugin_dirs = shared["plugin_dirs"]
    is_plugin = command.startswith("plugin.")
    plugins = Plugins(flag_dirs=plugin_dirs, app=app if is_plugin or command == "plugin-bundle" else None)

    # Commands that need no device.
    if command == "devices":
        names = {d["udid"]: n for n, d in Devices().load().items()}
        return out([{"nickname": names.get(t["udid"]), **t} for t in list_targets()])
    if command == "register-device":
        return out(register_device(args))
    if command == "registered-devices":
        return out(registered_devices())
    if command == "config":
        return out(config_command(args))
    if command == "probe-package":
        usage = "probe-package add|remove|status <app.xcodeproj> [--target <name>] [--debug <configuration>]... [--branch <b> | --version <v>]"
        options, positional = parse_options(
            args, {"--target": "value", "--debug": "list", "--branch": "value", "--version": "value"}, command
        )
        if len(positional) != 2 or positional[0] not in ("add", "remove", "status"):
            raise CtlError(f"usage: {usage}")
        if options.get("branch") and options.get("version"):
            raise CtlError("probe-package: --branch or --version, not both")
        return out(probe_package(
            positional[0], positional[1], target=options.get("target"), debug=options.get("debug") or ["Debug"],
            branch=options.get("branch"), version=options.get("version"),
        ))  # fmt: skip
    if command == "plugin-list":
        return out({"path": plugins.dirs, "plugins": plugins.found()})
    if command == "plugin-bundle":
        usage = "plugin-bundle <name> [<bundle id> | --reset]"
        name = _required(_first(args), usage)
        if len(args) > 2:
            raise CtlError(f"usage: {usage}")
        plugins.load(name)
        if len(args) == 2:
            set_plugin_bundle(name, None if args[1] == "--reset" else args[1])
        return out(Plugins(flag_dirs=plugin_dirs).bundle_for(name))
    if command == "plugin-path":
        action = args[0] if args else "list"
        directory = args[1] if len(args) > 1 else None
        if action == "list":
            return out(load_config()["pluginDirs"])
        if action == "add":
            return out(add_plugin_dir(_required(directory, "plugin-path add <dir>")))
        if action == "remove":
            return out(remove_plugin_dir(_required(directory, "plugin-path remove <dir>")))
        raise CtlError("usage: plugin-path [list | add <dir> | remove <dir>]")

    namespace = command.removeprefix("plugin.")
    if is_plugin and (not args or args[0] == "help"):
        return out(plugins.invoke(namespace, ["help"], None))

    def connected():
        nickname, device = choose_device(shared["device"])
        target = target_for(device["udid"], device["kind"])
        runner = Runner(nickname, device, target)
        d = Driver(nickname, target, runner, yes=shared["yes"], guards_for=plugins.guards_for)
        if command not in ("record", "recording-annotation", "runner"):
            journal.watch(d)
        return d

    def driver():
        d = connected()
        d.runner.require()
        return d

    if is_plugin:
        plugins.load(namespace)
        journal.hide(args[1:], needs_success=True)
        return show(plugins.invoke(namespace, args, driver()))

    if command == "runner":
        usage = "runner status | install [--idle <minutes>] | upgrade [--force] | start [--idle <minutes>] | stop"
        action = args[0] if args else "status"
        spec = {"install": {"--idle": "value"}, "upgrade": {"--force": "flag"}, "start": {"--idle": "value"}}
        if action not in ("status", "install", "upgrade", "start", "stop"):
            raise CtlError(f"usage: {usage}")
        options, positional = parse_options(args[1:], spec.get(action, {}), f"runner {action}")
        if positional:
            raise CtlError(f"usage: {usage}")
        runner = connected().runner
        if action in ("install", "start"):
            return show(getattr(runner, action)(idle_minutes=_number(options.get("idle"), "idle")))
        if action == "upgrade":
            return show(runner.upgrade(force=options.get("force", False)))
        return show(getattr(runner, action)())
    if command == "status":
        return show(driver().status())
    if command == "record":
        usage = "record start [--session <id>] [--dir <folder>] [--time-limit <s>] [--idle-timeout <s>] | stop | status"
        action = _first(args)
        if action not in ("start", "stop", "status"):
            raise CtlError(f"usage: {usage}")
        spec = {"--session": "value", "--dir": "value", "--time-limit": "value", "--idle-timeout": "value"} if action == "start" else {}
        options, positional = parse_options(args[1:], spec, f"record {action}")
        if positional:
            raise CtlError(f"usage: {usage}")
        d = connected()
        recording = Recording(d.target, d.cache_dir)
        if action == "status":
            return show(recording.status())
        if action == "stop":
            return show(recording.stop())
        d.target.require_ready()
        d.target.require_unlocked()
        given = {"time_limit": "time-limit", "idle_timeout": "idle-timeout"}
        chosen = {name: _number(options[flag], flag) for name, flag in given.items() if flag in options}
        return show(recording.start(d.nickname, session=options.get("session"), directory=options.get("dir"), **chosen))
    if command == "recording-annotation":
        text = _required(" ".join(a for a in args if a != "--"), "recording-annotation <text>")
        d = connected()
        return show(Recording(d.target, d.cache_dir).annotate(text, issued=journal.began))
    if command == "snapshot":
        options, _ = parse_options(args, {"--text": "flag"}, command)
        ui = driver().snapshot(app)
        if not options.get("text"):
            return show(ui.elements)
        rows = []
        for e in ui.elements:
            d = describe_element(e)
            label = json.dumps(e.text, ensure_ascii=False)
            if e.placeholder and not e.value:
                label += f" placeholder={json.dumps(e.placeholder, ensure_ascii=False)}"
            if e.editable and e.label:
                label = f"{json.dumps(e.label, ensure_ascii=False)}={label}"
            flags = ",".join(d.get("flags", []))
            rows.append(f"{d['ref']:<4} {e.id or '-':<28} {e.type:<16} {label} {flags}".rstrip())
        if ui.keyboard:
            rows.append(f"(keyboard from y={ui.keyboard[1]:g})")
        return show_lines(rows)
    if command == "find":
        target = _required(" ".join(args), "find <target>")
        return show(driver().snapshot(app).matches(target))
    if command == "text":
        return show(driver().ui(app).texts())
    if command == "click":
        return show(driver().click(_required(" ".join(args), "click <target>")))
    if command == "type":
        options, positional = parse_options(args, {"--append": "flag", "--submit": "flag", "--focused": "flag"}, command)
        target = None
        if not options.pop("focused", False):
            target = _required(positional.pop(0) if positional else None, "type <target> <text>  |  type --focused <text>")
        if not positional:
            raise CtlError('type: no text given (pass "" to clear a field)')
        journal.hide(positional)
        return show(driver().type(target, " ".join(positional), **options))
    if command == "press":
        return show(driver().press(*args))
    if command == "hide-keyboard":
        return show(driver().hide_keyboard())
    if command == "tap":
        x, y = (args + [None, None])[:2]
        return show(driver().tap(x, y))
    if command == "swipe":
        return show(driver().swipe(*args[:5]))
    if command == "scroll":
        options, positional = parse_options(args, {"--in": "value"}, command)
        return show(driver().scroll(positional[0] if positional else "down", target=options.get("in")))
    if command == "wait":
        spec = {"--text": "list", "--id": "list", "--gone": "flag", "--timeout": "value", "--interval": "value"}
        options, positional = parse_options(args, spec, command)
        if positional:
            raise CtlError(f"wait: unexpected argument '{positional[0]}' (use --text or --id)")
        options["timeout"] = _number(options.get("timeout"), "timeout", 30)
        options["interval"] = _number(options.get("interval"), "interval", 300) / 1000
        return show(driver().wait(app=app, **options))
    if command == "screenshot":
        return show(connected().screenshot(_first(args)))
    if command == "logs":
        if _first(args) == "mark":
            return show({"mark": connected().log_mark()})
        spec = {"--grep": "value", "--since": "value", "--app": "value", "--subsystem": "value", "--category": "value",
                "--limit": "value", "--text": "flag"}  # fmt: skip
        options, positional = parse_options(args, spec, command)
        if positional:
            raise CtlError(f"logs: unexpected argument '{positional[0]}'")
        result = connected().logs(
            grep=options.get("grep"), since=options.get("since"), app=options.get("app") or app,
            subsystem=options.get("subsystem"), category=options.get("category"),
            limit=_number(options.get("limit"), "limit", 500),
        )  # fmt: skip
        return show_lines(result["lines"]) if options.get("text") else show(result)
    if command == "probe":
        action = _first(args) or "info"
        if action == "info":
            return show(connected().probe_info(app))
        if action == "state":
            return show(connected().probe_state(app, args[1:]))
        if action == "call":
            options, positional = parse_options(args[1:], {"--timeout": "value"}, "probe call")
            name = _required(_first(positional), "probe call <name> [<key>=<value>...] [--timeout s]")
            return show(connected().probe_call(app, name, probe_arguments(positional[1:]),
                                               timeout=_number(options.get("timeout"), "timeout", 10)))  # fmt: skip
        if action == "pull":
            if len(args) != 3:
                raise CtlError("usage: probe pull <name> <file or folder>")
            return show(connected().probe_pull(app, args[1], args[2]))
        raise CtlError("usage: probe [state [<key>...] | call <name> [<key>=<value>...] [--timeout s] | pull <name> <dest>]")
    if command == "app":
        return show(driver().app_info(_required(_first(args), "app <bundle id>")))
    if command == "launch":
        _, positional = parse_options(args, {}, command)
        bundle_id = _required(_first(positional), "launch <bundle id> [-- <arguments>...]")
        return show(driver().launch(bundle_id, positional[1:]))
    if command in ("stop", "restart"):
        bundle_id = _required(_first(args), f"{command} <bundle id>")
        return show(getattr(driver(), command)(bundle_id))
    if command == "install":
        return show(connected().install(_required(_first(args), "install <app>")))
    if command == "add-picture":
        options, positional = parse_options(args, {"--ahead": "value", "--tag": "value"}, command)
        if len(positional) != 1:
            raise CtlError("usage: add-picture <file> [--tag <tag>] [--ahead <seconds>]")
        ahead = _number(options.get("ahead"), "ahead", 0)
        return show(driver().add_picture(positional[0], tag=options.get("tag", "cli"), ahead=ahead))
    if command == "remove-pictures":
        if len(args) > 1:
            raise CtlError("usage: remove-pictures [<tag>]")
        return show(driver().remove_pictures(_first(args)))
    if command == "add-file":
        if len(args) != 2:
            raise CtlError("usage: add-file <file> <subpath>")
        return show(driver().add_file(*args))
    if command == "remove-files":
        if len(args) > 1:
            raise CtlError("usage: remove-files [<subpath>]")
        return show(driver().remove_files(_first(args)))
    raise CtlError(f"Unknown command: {command} (see: ios-session-ctl help)")


def _message(err):
    if isinstance(err, CtlError) or type(err) in (Exception, ValueError, RuntimeError):
        return str(err)
    return f"{type(err).__name__}: {err}"


def main(argv=None):
    """Run one command and return its exit status."""
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    journal = Journal(argv)
    code, error = 1, None
    try:
        try:
            code = _run(argv, journal) or 0
        except BrokenPipeError:
            raise
        except Exception as err:
            error = _message(err)
            code = err.exit_code if isinstance(err, CtlError) else 1
            out({"error": error})
            if os.environ.get("IOS_SESSION_CTL_DEBUG"):
                traceback.print_exc()
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = 1
    except KeyboardInterrupt:
        code, error = 130, "interrupted"
    journal.finish(code, error)
    return code


def entry():
    sys.exit(main())


if __name__ == "__main__":
    entry()
