# Plugin for the sample app: the smallest complete example of a logical view.
#
#   ios-session-ctl --plugin-dir sample-app/automation plugin.sample status

# Each screen, by an element only it has.
SCREENS = {
    "home": {"name_input", "settings_button"},
    "settings": {"greet_count_text", "erase_button"},
    "attachments": {"attach_image_button", "attach_file_button"},
}


class Plugin:
    # The bundle id the sample app is built with for a simulator. For a device, the runner's prefix is
    # ios-session-ctl.<team ID>, and `variants` recognises those builds as this app too.
    bundle_id = "ios-session-ctl.local.sample"
    variants = r"^ios-session-ctl\.[\w-]+\.sample$"

    # Controls that only --yes may press, also through the core `click` and `tap`.
    guards = [{"id": "erase_button", "reason": "Erase data deletes the app's saved state"}]

    def __init__(self, asc):
        self.asc = asc

    def help(self):
        return {
            "namespace": "sample",
            "methods": {
                "status": "status — installed version, state, current screen.",
                "screen": "screen — the current screen and what it shows.",
                "open": "open <home|settings|attachments> — go to a screen, starting the app if needed.",
                "greet": "greet <name> — fill in the name, press Greet, return the greeting.",
                "state": "state — saved values, read from the app's UserDefaults.",
                "restart": "restart — stop the app and start it again.",
                "erase": "erase — press Erase data and confirm (needs --yes).",
                "attach-image": "attach-image <picture> — put a picture from this computer in the photo library and attach it.",
                "attach-file": "attach-file <file> — put a file, such as a PDF, where the Files picker finds it, and attach it.",
                "model": "model — the app's model, as its probe handler answers (a debug build, in front).",
                "set-greet-count": "set-greet-count <n> — set the number of greetings, through the app's probe.",
                "greeting": "greeting — the last greeting, as the app published it to its probe.",
                "log": "log [--grep S] — what the app logged under its subsystem (on an iPhone, through its probe).",
            },
        }

    # ---- the logical view ------------------------------------------------------------------------------------

    def _where(self):
        """Which screen is up, or None if the app is not in front."""
        if not self.asc.front():
            return None
        ids = {e.id for e in self.asc.ui().elements}
        return next((name for name, markers in SCREENS.items() if markers & ids), "unknown")

    def status(self):
        info = self.asc.info()
        return {**info, "screen": self._where() if info.get("state") == "foreground" else None}

    def screen(self):
        screen = self._where()
        if not screen:
            return {"screen": None, "note": "The app is not in front. Use: open home"}
        ui = self.asc.ui()

        def text(element_id):
            element = ui.find({"id": element_id})
            return element.text if element else None

        if screen == "home":
            return {"screen": screen, "name": text("name_input"), "greeting": text("greeting_text")}
        if screen == "settings":
            return {"screen": screen, "greetings": text("greet_count_text")}
        if screen == "attachments":
            return {"screen": screen, "image": text("image_text"), "file": text("file_text")}
        return {"screen": screen}

    def open(self, screen="home"):
        if screen not in SCREENS:
            raise ValueError(f"open takes {', '.join(SCREENS)}")
        self.asc.launch()
        at = self._where()
        if at == screen:
            return self.screen()
        if at != "home":
            self._back_home()
        if screen != "home":
            self.asc.click({"id": f"{screen}_button"})
        self.asc.wait_for(lambda: self._where() == screen, timeout=10, what=f"the {screen} screen")
        return self.screen()

    def _back_home(self):
        back = self.asc.ui().find({"id": "BackButton"})
        if back:
            self.asc.click(back)
        self.asc.wait_for(lambda: self._where() == "home", timeout=10, what="the home screen")

    def greet(self, name):
        self.open("home")
        self.asc.type({"id": "name_input"}, name)
        self.asc.click({"id": "greet_button"})
        return self.asc.wait_for_element({"id": "greeting_text"}, timeout=10).text

    def state(self):
        return self.asc.prefs(["greetCount", "lastName"])

    # ---- through the app's probe (ISCProbe, in the debug build): its handlers and values are this app's own --------

    def model(self):
        return self.asc.probe_call("model")

    def set_greet_count(self, count):
        return {"greetCount": self.asc.probe_call("set-greet-count", count=int(count))}

    def greeting(self):
        return self.asc.probe_state("greeting").get("greeting")

    def log(self, *options):
        grep = options[1] if len(options) == 2 and options[0] == "--grep" else None
        return self.asc.logs(subsystem="ios-session-ctl.sample", grep=grep, limit=50)["lines"]

    def restart(self):
        self.asc.restart()
        return self.status()

    def erase(self):
        self.open("settings")
        self.asc.click({"id": "erase_button"})  # refused without --yes
        self.asc.click(self.asc.wait_for_element({"id": "erase_confirm_button"}, timeout=5))
        self.asc.wait_for(lambda: self.asc.ui().find({"id": "greet_count_text"}).text == "Greetings: 0", timeout=5,
                          what="the count to be 0")
        return self.screen()

    def attach_image(self, picture):
        self.open("attachments")
        # An hour ahead, so that no other picture in the library has its label.
        date = self.asc.add_picture(picture, ahead=3600)["date"]
        self.asc.click({"id": "attach_image_button"})
        self.asc.pick_picture(date)
        self.asc.wait_for(lambda: self.asc.ui().find({"id": "image_text"}).text != "No picture", timeout=15,
                          what="the picture to be attached")
        return self.screen()

    def attach_file(self, file):
        self.open("attachments")
        name = self.asc.add_file(file)["name"]
        self.asc.click({"id": "attach_file_button"})
        self.asc.pick_file(name)
        self.asc.wait_for(lambda: name.rpartition(".")[0] in self.asc.ui().find({"id": "file_text"}).text, timeout=15,
                          what="the file to be attached")
        return self.screen()
