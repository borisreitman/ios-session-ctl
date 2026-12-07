"""The `asc` object every plugin gets: the driver, bound to the plugin's app.

Actions (click, type, press, scroll) are refused when another app is in front. `pick_picture` and `pick_file` are
made for the system's photo and Files pickers, which show inside the app. To answer a system alert, such as a
permission prompt, say so in that one call:

    asc.click({"text": "Allow"}, allow=asc.permission_prompts)

Durations are in seconds.
"""

import time
from pathlib import Path

from .ui import show_target

PERMISSION_PROMPTS = ("com.apple.springboard",)  # system alerts belong to SpringBoard


class AppSession:
    def __init__(self, driver, bundle_id):
        self.driver = driver
        self.bundle_id = bundle_id

    @property
    def yes(self):
        """Whether --yes was given."""
        return self.driver.yes

    @property
    def is_simulator(self):
        return self.driver.target.is_simulator

    def sleep(self, seconds):
        time.sleep(seconds)

    # looking
    def front(self):
        """Whether this app is in front."""
        return self.driver.front() == self.bundle_id

    def ui(self):
        """The app's elements, with a system alert's if one is showing. An error if the app is not in front."""
        return self.driver.ui(self.bundle_id)

    def screenshot(self, path=None):
        return self.driver.screenshot(path)

    def pixels(self):
        """The colors on screen, looked up by points as frames give them: `rgb(x, y)`, `width`, `height`, `scale`."""
        return self.driver.pixels(self.bundle_id)

    # acting, on this app only unless a call passes `allow`: a bundle id or a list of them
    @property
    def permission_prompts(self):
        return PERMISSION_PROMPTS

    def _only(self, allow):
        extra = [allow] if isinstance(allow, str) else list(allow or [])
        return [self.bundle_id, *extra]

    def click(self, target, allow=None):
        return self.driver.click(target, only=self._only(allow))

    def tap(self, x, y, allow=None):
        """Tap a point, in points, such as the middle of an element that `ui().all` has but `click` will not take
        (a picture without a label). Guards apply."""
        return self.driver.tap(x, y, only=self._only(allow))

    def type(self, target, text, allow=None, append=False, submit=False):
        return self.driver.type(target, text, append=append, submit=submit, only=self._only(allow))

    def press(self, *keys, allow=None):
        """Keys of the keyboard: enter, delete, tab, escape, space."""
        return self.driver.press(*keys, only=self._only(allow))

    def scroll(self, direction="down", allow=None, target=None):
        return self.driver.scroll(direction, target=target, only=self._only(allow))

    def hide_keyboard(self, allow=None):
        return self.driver.hide_keyboard(only=self._only(allow))

    # waiting
    def wait_for(self, fn, **options):
        return self.driver.wait_for(fn, **options)

    def wait(self, **criteria):
        return self.driver.wait(**{"app": self.bundle_id, **criteria})

    def wait_for_element(self, target, **options):
        """Wait for an element and return it."""
        return self.wait_for(lambda: self.ui().find(target), **{"what": show_target(target), **options})

    # the app
    def info(self):
        return self.driver.app_info(self.bundle_id)

    def launch(self, arguments=None):
        return self.driver.launch(self.bundle_id, arguments)

    def stop(self):
        return self.driver.stop(self.bundle_id)

    def restart(self):
        return self.driver.restart(self.bundle_id)

    # the photo library: pictures are tagged with the app's bundle id, and only those are removed
    def add_picture(self, file, ahead=0):
        return self.driver.add_picture(file, tag=self.bundle_id, ahead=ahead)

    def remove_pictures(self):
        return self.driver.remove_pictures(self.bundle_id)

    def pick_picture(self, date, timeout=20):
        """Pick the picture of this date in the photo picker, which the app has just opened."""
        return self.driver.pick_picture(date, self.bundle_id, timeout)

    # files for the Files picker: in a folder named after the app
    def add_file(self, file):
        return self.driver.add_file(file, f"{self.bundle_id}/{Path(file).name}")

    def remove_files(self):
        return self.driver.remove_files(self.bundle_id)

    def pick_file(self, name, timeout=20):
        """Pick the file of this name, as `add_file` returned it, in the Files picker the app has just opened."""
        return self.driver.pick_file(name, self.bundle_id, timeout)

    # its insides (an app built by its developer)
    def log_mark(self):
        return self.driver.log_mark()

    def logs(self, **options):
        return self.driver.logs(**{"app": self.bundle_id, **options})

    def list_files(self, directory="."):
        return self.driver.list_files(self.bundle_id, directory)

    def prefs(self, keys, file=None):
        """Chosen keys of the app's UserDefaults."""
        return self.driver.prefs(self.bundle_id, keys, file)

    # the probe: ISCProbe, built into a debug build of the app. What it offers beyond the log is the app's own: the
    # values it publishes with ISCProbe.set, and the handlers it registers with ISCProbe.handle. See Sources/ISCProbe.
    def probe(self):
        """That the app has the probe: its version, process id, and the handlers it registered."""
        return self.driver.probe_info(self.bundle_id)

    def probe_state(self, *keys):
        """The values the app published with ISCProbe.set: all, or those named."""
        return self.driver.probe_state(self.bundle_id, list(keys))

    def probe_call(self, name, timeout=10, **arguments):
        """Ask the handler the app registered as `name` with ISCProbe.handle, with these arguments, and return what
        it answers. Its errors are raised. The app has to be running in front."""
        return self.driver.probe_call(self.bundle_id, name, arguments, timeout=timeout)

    def probe_pull(self, name, destination):
        """Copy a file a handler wrote in ISCProbe.files to `destination` on this computer, then remove it from the
        app. The app has to be running in front."""
        return self.driver.probe_pull(self.bundle_id, name, destination)
