# ios-session-ctl

Drive an app on an iOS simulator or a connected iPhone from the shell, with plugins that give a logical view of a
particular app. It is meant for testing and development, including by coding agents: instead of "tap at 195,271", a
plugin offers "greet Ada" or "attach this PDF".

```
you / test / agent --> CLI (Python) --TCP--> runner (XCUITest, stays running on the simulator or iPhone) --> any app
```

- **Nothing has to be added to the tested app.** The runner looks at it from outside, through XCUITest, Apple's own
  UI automation, as a UI test would. A debug build may include the [probe](#the-probe), for its log on an iPhone and
  for what its plugin wants to see or do inside it.
- **The system's photo and Files pickers work.** A test can put a picture in the photo library, or a PDF where the
  Files picker finds it, and have the app pick it as a person would.
- **No server on the computer.** Each command is one process. Plugins are Python files and run on the computer.
- **JSON output.** Errors are `{"error": ...}` with a non-zero exit status; 124 is a timeout.

It is the iOS counterpart of [android-session-ctl](https://github.com/borisreitman/android-session-ctl), with the same commands where iOS allows.

## License

[MIT](LICENSE).

It can read whatever is on the simulator's or iPhone's screen, tap and type. The [runner](#the-runner) that does it is
built on your computer from its source, in [`runner/`](runner).

## Requirements

- A Mac with Xcode (tried with Xcode 27.2), and its command line tools selected.
- Python 3.10 or later. One package, `cryptography`, goes into the repository's `.venv`. The `/usr/bin/python3` that
  comes with macOS is too old.
- A simulator, or an iPhone connected by cable, with:
  - **Developer Mode** on (Settings → Privacy & Security → Developer Mode).
  - **Settings → Developer → Enable UI Automation** on.
  - A development team to sign the runner: any Apple ID's team works in Xcode, but a free one's builds expire
    after 7 days and must be trusted under Settings → General → VPN & Device Management.
- Tried on an iPhone 17e simulator with iOS 27.2, and an iPhone 13 mini with iOS 27.2.1.

## Setup

1. Install the command, from the repository:

   ```bash
   python3 -m venv .venv && .venv/bin/pip install -e .
   cp doc/ios-session-ctl ~/bin/ && chmod +x ~/bin/ios-session-ctl
   # then set ROOT in ~/bin/ios-session-ctl to where this repository is
   ```

   Without the copy in `~/bin`, use `.venv/bin/ios-session-ctl`.
2. [Register](#devices) each simulator or iPhone, and put the [runner](#the-runner) on it:

   ```bash
   ios-session-ctl devices                                   # booted simulators and connected iPhones
   ios-session-ctl register-device sim 0A1B2C3D-4E5F-...     # once: your nickname, the udid `devices` shows
   ios-session-ctl register-device mini 00008110-0001... --team ABCDE12345
   ios-session-ctl -d mini runner install                    # once for each; builds, installs, starts
   ios-session-ctl -d mini status
   ```

   **The team ID is yours, not the repository's.** It is in Xcode under Settings → Accounts, or in a project's
   Signing & Capabilities. Give it per device with `--team`, once for all devices with `config team <ID>`, or in
   `$IOS_SESSION_CTL_TEAM`. A simulator needs none.

**Use a test device.** A computer that runs the runner can see the screen and act on every app.

With several available, name one with `-d <nickname|udid|name>` or `$IOS_SESSION_CTL_DEVICE`. The tool never guesses
between them.

## Devices

A simulator or device has to be registered before it can be used, much like a host in `~/.ssh/config`. They are kept
in `~/.config/ios-session-ctl/devices.json`:

```json
{
  "sim": {"udid": "0A1B2C3D-4E5F-6A7B-8C9D-0E1F2A3B4C5D", "kind": "simulator", "port": 8790},
  "mini": {"udid": "00008110-0001234567890ABC", "kind": "device", "port": 8791, "team": "ABCDE12345"}
}
```

| Property | Meaning |
|---|---|
| `udid` | required: as `devices` shows it |
| `kind` | required: `simulator` or `device` |
| `port` | where the runner listens. Chosen at registration, from 8790; `--port` chooses it |
| `team` | a device's development team, to sign the runner with. Else `config team`, else `$IOS_SESSION_CTL_TEAM` |

`register-device <nickname> [<udid>] [--port <number>] [--team <ID>]` with a nickname already registered renames it or
changes its port or team. Without a udid, it takes the one simulator booted or iPhone connected.

The runner's bundle ids begin with `ios-session-ctl.local` on a simulator, and `ios-session-ctl.<team ID>` on a device,
so that they are unique to the team. `config bundle-prefix <prefix>` chooses another.

## Looking and acting

Work in a loop: **look, act, wait, look again.**

```bash
ios-session-ctl launch com.example.app
ios-session-ctl snapshot --text                 # elements with refs e1, e2, ...
ios-session-ctl type name_input "Ada"
ios-session-ctl click greet_button
ios-session-ctl wait --text "Hello, Ada" --timeout 10
ios-session-ctl screenshot shot.png
```

| Command | What it does |
|---|---|
| `devices`, `registered-devices` | available simulators and iPhones; [registered](#devices) ones |
| `register-device <nickname> [<udid>]` | define one, which every other command needs |
| `config [team <ID> \| bundle-prefix <p>]` | defaults for every device |
| `runner status\|install\|upgrade\|start\|stop` | the [runner](#the-runner) |
| `status` | model, iOS version, lock, the app in front, keyboard, runner |
| `snapshot [--text]` | elements on screen, with refs |
| `find <target>`, `text` | matching elements; the visible texts |
| `click <target>` | tap an element |
| `type <target> <text> [--append] [--submit]` | replace a field's contents, or add to them; then Return |
| `type --focused <text> [--submit]` | type into whatever has the focus |
| `press <key>...` | `home`, `enter`, `delete`, `tab`, `escape`, `space`; `volumeup`, `volumedown` on a device |
| `hide-keyboard` | press the keyboard's Done button, where the app has one |
| `scroll [down\|up\|left\|right] [--in <target>]` | scroll the largest scrollable area, or the one named |
| `tap <x> <y>`, `swipe <x1> <y1> <x2> <y2> [ms]` | by coordinates, in points |
| `wait <criteria> [--gone] [--timeout s] [--interval ms]` | `--text` (part of a text, ignoring case), `--id`; 124 on timeout |
| `screenshot [path]` | PNG |
| `record start\|stop\|status`, `recording-annotation <text>` | a [video of the screen](#recording) and the commands run meanwhile |
| `logs [--app B] [--subsystem S] [--category C] [--grep S\|/re/] [--since MARK] [--text]` | a simulator's log; on an iPhone, the one the app's [probe](#the-probe) keeps |
| `logs mark` | the time, to pass to `--since` later |
| `probe`, `probe state [<key>...]`, `probe call <name> [<key>=<value>...]`, `probe pull <name> <dest>` | the app's [probe](#the-probe) |
| `probe-package add \| remove \| status <app.xcodeproj>` | put the probe into an app's Xcode project, Debug builds alone, or take it out |
| `app <bundle id>` | installed version, state, process id |
| `launch <bundle id> [-- <arguments>...]` | bring it to the front; with arguments, start it afresh with them |
| `stop`, `restart <bundle id>` | |
| `install <app>` | a `.app` built for that simulator or device, or an `.ipa`; keeps the app's data |
| `add-picture <file> [--tag T] [--ahead s]`, `remove-pictures [<tag>]` | [pictures](#pictures) in the photo library |
| `add-file <file> <subpath>`, `remove-files [<subpath>]` | [files](#files), such as PDFs, for the Files picker |
| `help` | all of the above |

**Which app.** A command looks at the app in front, unless `--app <bundle id>` names another. The app in front is
found by asking the runner about the installed apps, the one last used first.

**Targets.** A target is a ref from the last snapshot (`e4`), an accessibility identifier, or the exact label, value or
placeholder. `id:<id>` and `text:<text>` say which. A target that matches several elements is refused. A ref is refused
as *stale* when its element has moved or changed since the snapshot; so is a tap, when what was to be tapped is no
longer there just before it.

**Give controls accessibility identifiers** (`.accessibilityIdentifier("greet_button")` in SwiftUI). They are what
targets and plugins rely on, as resource ids are on Android.

`click` and `type` refuse disabled elements, and elements under the keyboard. A system alert, such as a permission
prompt, is part of every snapshot while it shows; its elements are SpringBoard's.

**A locked device is an error.** Commands that look at or touch the screen fail if it is locked, and say so.

### Pictures

```bash
ios-session-ctl add-picture photo.png --ahead 3600     # {"date": "2026-12-07T01:28:00", "tag": "cli", ...}
ios-session-ctl remove-pictures                       # all this tool added; or those of one tag
```

- The picture goes into the photo library, dated now and `--ahead` seconds, to the minute, by this computer's clock.
  The photo picker labels it with that date, `Photo, December 07, 1:28 AM`, which is how a plugin finds it: **give it a
  date no other picture has**, as `--ahead` does.
- The runner's host app adds it, and removes it again. The first time, iOS asks whether the host app, *Session Ctl*,
  may use the photo library; the runner answers **Allow Full Access**. Removing pictures, iOS asks to confirm; the runner
  presses **Delete**.
- Only pictures this tool added are removed. **They are [temporary](#temporary-files).**

Plugins have `asc.add_picture(file, ahead=)` and `asc.remove_pictures()`, tagged with the app's bundle id, and
`asc.pick_picture(date)`:

```python
date = asc.add_picture(file, ahead=3600)["date"]
asc.click({"id": "attach_image_button"})   # whatever opens the photo picker in this app
asc.pick_picture(date)
```

It finds the picture by its label, taps it, presses **Add** where the picker waits for it, and returns when the picker
has closed. If two pictures have the label, or none shows within `timeout` seconds, none is picked and the picker is
closed. **The device needs English.**

### Files

```bash
ios-session-ctl add-file report.pdf trip/report.pdf    # {"path": "trip/report-3f9a2c1d.pdf", "name": "report-3f9a2c1d.pdf"}
ios-session-ctl remove-files trip                      # that folder; a file; or, without a path, all
```

- The file goes into the host app's Documents folder, which the Files picker shows as **On My iPhone → Session Ctl**.
- **The name gets a random ending,** so that a search finds this file alone. Take the name from the answer.
- **They are [temporary](#temporary-files) too.**

Plugins have `asc.add_file(file)`, `asc.remove_files()` and `asc.pick_file(name)`, which searches the Files picker for
the name, taps the file, and returns when the picker has closed. The app has to accept the file's type. On an iPhone
the picker's elements report frames from its own origin, below the status bar; `pick_file` finds that origin in the
app's tree and taps where they really are.

## Recording

```bash
ios-session-ctl record start --dir recordings
ios-session-ctl recording-annotation "Test greeting someone by name"
ios-session-ctl --plugin-dir sample-app/automation plugin.sample greet Ada
ios-session-ctl record stop
```

```
recordings/<session id>-<nickname>-<YYYYmmdd-HHMMSS>.mp4               the video
recordings/<session id>-<nickname>-<YYYYmmdd-HHMMSS>.commands.jsonl    the commands, written as they finish
```

The session ID is `--session <id>`, else `$IOS_SESSION_CTL_SESSION`, else eight new random characters. The history has
a `start` line, a `command` line for each command, an `annotation` line for each note and a `stop` line:

```json
{"event": "command", "at": 0.6, "time": "2026-12-06T23:30:06.098-07:00", "argv": ["plugin.sample", "greet", "Kay"], "exit": 0, "seconds": 4.9, "output": "Hello, Kay!"}
```

| | |
|---|---|
| Recorder | `simctl io recordVideo` for a simulator, `devicectl device capture screen-record` for an iPhone, run on this computer by a watcher that `record start` leaves running. Some iPhones refuse to record: an iPhone 13 mini with iOS 27.2.1 says *Screen Recording is not supported by this device* |
| Length | 180 s, or `--time-limit` up to 600 |
| Idle | stopped after 10 s without a command (`--idle-timeout`). A command counts for as long as it runs |
| One at a time | one recording for each device, open from `start` until `stop` |

**Redaction.** As in android-session-ctl: what `type` was given reads `(redacted)` unless the field was seen not to be
a password field, and a plugin method's arguments are redacted if it fails or types into a password field. Annotations
are never redacted. **The video shows whatever is on the screen.**

## Plugins

A plugin is a file, `<name>.py`, that describes one app: its screens, its actions and what must not be pressed by
accident. Keep it in the app's own repository and tell the tool where to look.

```bash
ios-session-ctl --plugin-dir sample-app/automation plugin.sample help
ios-session-ctl plugin-path add /path/to/app/automation       # remember the folder
ios-session-ctl plugin.sample greet Ada
ios-session-ctl plugin-list
```

Folders are searched in this order: `--plugin-dir`, `$IOS_SESSION_CTL_PLUGINS`, then the saved path.

[`sample-app/automation/sample.py`](sample-app/automation/sample.py) is a complete example. In outline:

```python
class Plugin:
    bundle_id = "com.example.app"                 # required: the app's usual bundle id
    variants = r"^com\.example\.app(\.\w+)*$"     # optional: other ids that are this app
    guards = [{"id": "erase_button", "reason": "Erases data"}]

    def __init__(self, asc):
        self.asc = asc

    def help(self):
        return {"namespace": "example", "methods": {"greet": "greet <name>"}}

    def greet(self, name):
        self.asc.type({"id": "name_input"}, name)
        self.asc.click({"id": "greet_button"})
        return self.asc.wait_for_element({"id": "greeting_text"}, timeout=10).text
```

- Every public method is a command: `say-hello` calls `say_hello`. Arguments arrive as strings.
- A method returns what is to be printed: anything JSON can hold, or elements.
- Prefer accessibility identifiers to labels, and both to coordinates.

| | `asc` |
|---|---|
| look | `front()`, `ui()` (elements: `find`, `matches`, `has`, `one`, `texts`, `contains_text`; `all` has also those not listed), `screenshot(path)`, `pixels()` |
| act | `click(target)`, `tap(x, y)`, `type(target, text, append=, submit=)`, `press(key, ...)`, `scroll(direction, target=)`, `hide_keyboard()` |
| wait | `wait_for(fn, timeout=, interval=, what=)`, `wait(text=, id=, gone=, timeout=)`, `wait_for_element(target, timeout=)`, `sleep(s)` |
| app | `info()`, `launch(arguments=)`, `stop()`, `restart()` |
| inside | `prefs(keys)` (UserDefaults), `list_files(dir)`, `logs(...)`, `log_mark()` |
| probe | `probe()`, `probe_state(*keys)`, `probe_call(name, timeout=, **arguments)`, `probe_pull(name, destination)`: see [the probe](#the-probe) |
| pictures | `add_picture(file, ahead=)`, `pick_picture(date, timeout=)`, `remove_pictures()` |
| files | `add_file(file)`, `pick_file(name, timeout=)`, `remove_files()` |
| other | `bundle_id`, `yes`, `is_simulator`, `permission_prompts` |

`pixels()` reads the screen's colors from a screenshot, by points as frames give them: `rgb(x, y)` returns
`(red, green, blue)`; `width`, `height` and `scale` describe the screen. It takes about a second on an iPhone. With it a
plugin can check what a picture shows. `tap(x, y)` taps a point in the plugin's app, for an element that `ui().all`
has but `click` will not take, such as a picture without a label. Guards still apply.

A plugin acts only on its own app. To answer a system alert, say so in that call:

```python
asc.click({"text": "Allow"}, allow=asc.permission_prompts)
```

`prefs` and `list_files` need an app built by its developer, as one run from Xcode is. On a simulator, `prefs` asks the
simulator for the values it holds now; on an iPhone, it reads the preferences file, which the system writes a moment
after the app changes a value.

### The probe

What the runner sees is what a person sees. For what only the app knows, a debug build can include **ISCProbe**, a Swift
package: this repository is one, with `Package.swift` at its root and the code in [`Sources/ISCProbe`](Sources/ISCProbe).
It gives:

- **The app's log on an iPhone,** where macOS lets only root read the system's: its `Logger` and `os_log` entries, and
  what it prints. `logs` reads it. What Apple's frameworks log in the app's process is left out, unless
  `start(systemLog: true)`.
- **What a plugin wants to see or do inside the app,** which the app defines and its plugin uses:
  - values the app publishes, with `ISCProbe.set(key, value)`, which the plugin reads with `asc.probe_state()`;
  - handlers the app registers, with `ISCProbe.handle(name) { arguments in ... }`, which the plugin calls with
    `asc.probe_call(name, key=value, ...)`. They run on the main actor.
  - files a handler writes in `ISCProbe.files`, which the plugin copies to this computer with
    `asc.probe_pull(name, destination)`, which then removes them from the app.

Put it into the app's Xcode project, and take it out again, with `probe-package`:

```bash
ios-session-ctl probe-package add MyApp.xcodeproj       # --target <name> if it has several apps
ios-session-ctl probe-package status MyApp.xcodeproj
ios-session-ctl probe-package remove MyApp.xcodeproj
```

`add` adds the package by this repository's URL (branch `main`, or `--branch`, or `--version`) and links its ISCProbe
product into the app target. Then, as Xcode itself cannot, it keeps the probe to the Debug configuration (or those
named with `--debug`):

- it sets the compilation condition `ISCPROBE` there (`SWIFT_ACTIVE_COMPILATION_CONDITIONS`);
- every other configuration excludes `ISCProbe.o` from the link (`EXCLUDED_SOURCE_FILE_NAMES`), so that a Release
  build holds none of it. (Xcode links a package's product in every configuration.)

`remove` takes all of that out of the project, and the package's pin from `Package.resolved`. `add` and `remove` change
only those lines of `project.pbxproj`. They read and write it with Tuist's [XcodeProj](https://github.com/tuist/XcodeProj),
in a Swift tool of its own, [`tools/probe-package`](tools/probe-package), which the first run builds (a minute or two).
It uses a fork with one fix: every release so far drops a product's local package when it writes a project. And before
it writes, it checks that nothing but the probe would change, and refuses otherwise; `remove` also searches the new
text, and `Package.resolved`, for any line that still mentions `ISCProbe`, `ISCPROBE` or `ios-session-ctl`, and refuses
to write if one does. In the app, put what uses the probe inside `#if ISCPROBE`, so that it is
compiled only in Debug builds, and only while the probe is in the project:

```swift
#if ISCPROBE
import ISCProbe
#endif

@main
struct MyApp: App {
    init() {
        #if ISCPROBE
        ISCProbe.start()
        ISCProbe.handle("cart") { _ in ["items": Cart.shared.items.count] }
        ISCProbe.handle("sign-in-as") { arguments in
            try Session.shared.signIn(as: arguments["user"] as? String ?? "")   // what a test may skip the screens for
            return true
        }
        #endif
    }
    ...
}
```

```python
class Plugin:
    def cart(self):
        return self.asc.probe_call("cart")["items"]
```

```bash
ios-session-ctl --app com.me.app probe                         # the probe's version and the handlers registered
ios-session-ctl --app com.me.app probe call sign-in-as user=kay
ios-session-ctl --app com.me.app probe pull report.pdf ~/Downloads/
ios-session-ctl --app com.me.app logs --subsystem com.me.app --text
```

- **Debug builds only.** With `probe-package add`, a Release build of the app holds none of the probe. Inside, the
  package compiles its code under `#if DEBUG` too, and does nothing in other builds. Not `#if canImport(ISCProbe)` in
  the app: a build folder keeps the module after the package is removed, and the link then fails.
- **By hand,** without `probe-package`: File → Add Package Dependencies, with this repository's URL
  (`https://github.com/borisreitman/ios-session-ctl`), or Add Local for a clone; then define `ISCPROBE` in the Debug
  configuration, or use `#if DEBUG`. Release builds then keep an empty shell of the package (its type names).
- **No server, no port.** The probe reads and writes files in the app's container, `Library/Caches/ios-session-ctl/`,
  and this computer copies them with `simctl` or `devicectl`: the log (`log.jsonl`, up to 2 MB, then `log.1.jsonl`),
  `state.json`, `probe.json`, and each call's request and answer.
- **A call needs the app running in front;** iOS suspends it in the background. It takes a second or two on an iPhone.
- **Handlers are not guarded** as taps are. Register only what a test may do.

The [sample app](sample-app/SampleApp/SampleApp.swift) includes it, and its plugin's `model`, `set-greet-count`,
`greeting` and `log` use it.

### Another build of the app

```bash
ios-session-ctl --app org.me.app.dev plugin.example status    # this once
ios-session-ctl plugin-bundle example org.me.app.dev          # remember it
ios-session-ctl plugin-bundle example --reset
```

### Guards

A guard names a control by `id` or `text`. Pressing it is refused unless `--yes` is given, also through the plain
`click` and `tap` commands, on the plugin's app and its variants. If a plugin on the path cannot be loaded, taps are
refused, because its guards might have forbidden them. Guards are a protection against accidents, not a barrier.

## The runner

A UI test that does not end: it waits for requests and acts through XCUITest. It is not part of any app.

```
CLI --TCP--> runner, on the simulator (127.0.0.1) or the iPhone (its address in Xcode's USB tunnel) --> any app
```

**It is required.** Every command that looks at or touches the screen makes sure it answers, and starts it again if it
has ended by itself.

```bash
ios-session-ctl runner install       # build it for this device, install it and its host app, start it
ios-session-ctl runner status
ios-session-ctl runner stop          # and leave it stopped, until `runner start`
ios-session-ctl runner start [--idle <minutes>]
ios-session-ctl runner upgrade [--force]
```

### How it works

| | |
|---|---|
| Source | [`runner/`](runner): an Xcode project. `Runner/` is the UI test; `Host/` is its host app, *Session Ctl* |
| Build | `xcodebuild build-for-testing`, into `~/.cache/ios-session-ctl/runner/<udid>/`. For a device, signed with its team, and `-allowProvisioningUpdates` lets Xcode make the profile |
| Run | `xcodebuild test-without-building`, left running in the background. **The runner lives as long as that process.** Its output is `runner.log` there |
| Settings | passed in the environment: the port, the address to listen on, this computer's public key, the idle limit |
| Address | a simulator's `127.0.0.1`; on an iPhone, its address in the tunnel Xcode keeps over USB. It listens there only, not on Wi-Fi |
| Idle | it exits after 10 minutes without a request, or `--idle` minutes |

| Request | What the runner does |
|---|---|
| `ping` | its version, process id, running time |
| `front` | which of a list of apps is in front |
| `dump` | an app's elements as a tree; any system alert; the keyboard's frame |
| `query` | elements found by XCUITest's own search, which reaches into the system pickers |
| `tap` | taps a point, if what was to be tapped is still there |
| `type` | taps a field, clears it (Select All, Delete), types; or types into what has the focus |
| `press`, `swipe` | keys and gestures |
| `launch`, `activate`, `terminate`, `state` | an app |
| `host` | starts the host app for a job (add or remove pictures, remove files), answering the system's prompts |
| `stop` | ends the test |

**Only one UI test runs on a device at a time.** Running UI tests from Xcode on it ends the runner; the next command
starts it again. Stop it first (`runner stop`) to keep it from taking the device back meanwhile.

### Temporary files

The pictures and files this tool adds are temporary, so that they do not pile up. They are removed:

| When | |
|---|---|
| The runner starts | if any were added since the last removal, as after the runner was killed |
| The runner exits after being idle | if any were added |

The host app removes everything in its Documents folder, and the pictures it added. Do not keep anything of your own
there.

### Security

Both ends sign with Ed25519, as in android-session-ctl, and no key is shared.

| Key pair | Made | Private half | Public half |
|---|---|---|---|
| this computer's | on first use | `~/.config/ios-session-ctl/runner-key.pem`, readable by you alone | given to the runner when it starts |
| the runner's | at each start | only in the runner's memory | printed in `xcodebuild`'s output, which this computer reads |

1. The computer sends a new random number.
2. The runner answers with its own new random number, and signs both.
3. The computer checks that signature. Only if it is the runner's does it send the request, signed with both numbers.
4. The runner checks that signature. Only if it is right does it act.

This proves who is at each end, but **encrypts nothing**. On a simulator, the runner's port is on this computer's
`127.0.0.1`, which any program here can reach: the signatures are what keep them out.

## Limits

- A locked device has to be unlocked by hand, and the runner cannot start on one.
- On an iPhone, `logs` reads only the log of an app with the [probe](#the-probe): macOS lets only root read the
  system's log.
- Screen recording does not work on every iPhone (see [Recording](#recording)).
- `hide-keyboard` needs a button for it; iOS has no general way to close the keyboard.
- The photo and Files pickers are made for English.
- Screens that the system protects, and secure text, show as they would in a screenshot.
- It is not a test framework. For repeatable tests, write XCUITest tests.

## Settings

| Variable | Meaning |
|---|---|
| `IOS_SESSION_CTL_DEVICE` | which device |
| `IOS_SESSION_CTL_TEAM` | the development team, when neither the device nor `config` names one |
| `IOS_SESSION_CTL_PLUGINS` | plugin folders, separated like `PATH` |
| `IOS_SESSION_CTL_SESSION` | the session ID in a [recording](#recording)'s file names |
| `IOS_SESSION_CTL_CONFIG_DIR` | default `~/.config/ios-session-ctl`: devices, config, plugin path, this computer's key |
| `IOS_SESSION_CTL_CACHE_DIR` | default `~/.cache/ios-session-ctl`: runner builds and state, refs |
| `IOS_SESSION_CTL_DEBUG` | print stack traces |

## Development

```bash
.venv/bin/python -m unittest discover -s tests -t .      # no simulator or device needed
sample-app/tools/build.sh <nickname>                      # build the sample app and install it there
# On an iPhone the sample app's bundle id holds the team: ios-session-ctl.<team ID>.sample. Say so once:
#   ios-session-ctl plugin-bundle sample ios-session-ctl.<team ID>.sample
ios-session-ctl --plugin-dir sample-app/automation plugin.sample greet Ada
ios-session-ctl --plugin-dir sample-app/automation plugin.sample attach-image photo.png
ios-session-ctl --plugin-dir sample-app/automation plugin.sample attach-file report.pdf
```

| Path | Contents |
|---|---|
| `ios_session_ctl/` | the command (`cli.py`), actions (`driver.py`), the runner's client (`runner.py`), `simctl` and `devicectl` (`xcrun.py`), screen parsing (`ui.py`), plugins, recording |
| `tools/probe-package/` | the Swift tool behind `probe-package`, which edits an app's Xcode project with XcodeProj |
| `runner/` | the runner and its host app. Raise `runnerVersion` in `Runner.swift` when you change it |
| `Package.swift`, `Sources/ISCProbe/` | ISCProbe, the Swift package a debug build of an app may include. Raise `Probe.version` when you change it |
| `sample-app/` | a small SwiftUI app, which can also attach a picture and a file, and its plugin |
| `tests/` | tests with stand-ins for the runner and Xcode's tools |
