"""App plugins. They live with the app they describe; this tool is told where to look."""

import hashlib
import importlib.util
import inspect
import os
import re
import sys

from .asc import AppSession
from .common import CtlError, load_config, save_config
from .xcrun import check_bundle_id

_NAMESPACE_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


def add_plugin_dir(directory, env=None):
    path = os.path.abspath(directory)
    if not os.path.isdir(path):
        raise CtlError(f"Not a directory: {path}")
    config = load_config(env)
    if path not in config["pluginDirs"]:
        config["pluginDirs"].append(path)
    save_config(config, env)
    return config["pluginDirs"]


def remove_plugin_dir(directory, env=None):
    path = os.path.abspath(directory)
    config = load_config(env)
    if path not in config["pluginDirs"]:
        raise CtlError(f"Not on the plugin path: {path}")
    config["pluginDirs"].remove(path)
    save_config(config, env)
    return config["pluginDirs"]


def set_plugin_bundle(namespace, bundle_id, env=None):
    """Save which bundle id a plugin drives on this computer; None goes back to its default."""
    config = load_config(env)
    if bundle_id is None:
        config["bundleIds"].pop(namespace, None)
    else:
        config["bundleIds"][namespace] = check_bundle_id(bundle_id)
    save_config(config, env)


def _import_file(namespace, file):
    """Run a plugin's file as a module, leaving no __pycache__ in the app's repository."""
    digest = hashlib.sha256(file.encode()).hexdigest()[:12]
    name = f"ios_session_ctl_plugin_{namespace.replace('-', '_')}_{digest}"
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    writes = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    finally:
        sys.dont_write_bytecode = writes
    return module


def _is_method(plugin, name):
    """Whether the class, or one it extends, defines a public method of that name."""
    if name.startswith("_"):
        return False
    for cls in plugin.__mro__[:-1]:
        if name in vars(cls):
            return inspect.isfunction(vars(cls)[name]) or isinstance(vars(cls)[name], (staticmethod, classmethod))
    return False


class Plugins:
    def __init__(self, flag_dirs=(), app=None, env=None):
        """Folders in priority order: --plugin-dir, then the environment, then the saved path.
        `app` is --app: the bundle id for the plugin being invoked."""
        env = os.environ if env is None else env
        self.app = None if app is None else check_bundle_id(app)
        config = load_config(env)
        self.saved = config["bundleIds"]
        self.invoked = None
        from_env = [d for d in env.get("IOS_SESSION_CTL_PLUGINS", "").split(os.pathsep) if d]
        self.dirs = (
            [{"dir": os.path.abspath(d), "from": "--plugin-dir"} for d in flag_dirs]
            + [{"dir": os.path.abspath(d), "from": "env"} for d in from_env]
            + [{"dir": d, "from": "config"} for d in config["pluginDirs"]]
        )
        self.loaded = {}

    def found(self):
        """Every `<namespace>.py` on the path; the first of a name wins."""
        found = []
        first = {}
        for entry in self.dirs:
            try:
                names = sorted(os.listdir(entry["dir"]))
            except OSError:
                continue
            for name in names:
                namespace = name.removesuffix(".py")
                if not name.endswith(".py") or not _NAMESPACE_RE.fullmatch(namespace):
                    continue
                file = os.path.join(entry["dir"], name)
                if first.get(namespace) == file:
                    continue
                shadowed = {"shadowedBy": first[namespace]} if namespace in first else {}
                found.append({"namespace": namespace, "file": file, "from": entry["from"], **shadowed})
                first.setdefault(namespace, file)
        return found

    def load(self, namespace):
        if namespace in self.loaded:
            return self.loaded[namespace]
        entry = next((p for p in self.found() if p["namespace"] == namespace and "shadowedBy" not in p), None)
        if not entry:
            searched = ", ".join(d["dir"] for d in self.dirs) or "(no folders; add one with `plugin-path add <dir>`)"
            raise CtlError(f"No plugin '{namespace}'. Looked in: {searched}")
        plugin = getattr(_import_file(namespace, entry["file"]), "Plugin", None)
        if not isinstance(plugin, type):
            raise CtlError(f"{entry['file']} must define `class Plugin`")
        if not isinstance(getattr(plugin, "bundle_id", None), str):
            raise CtlError(f'{entry["file"]}: Plugin needs `bundle_id = "<the app\'s bundle id>"`')
        self.loaded[namespace] = plugin
        return plugin

    def bundle_for(self, namespace):
        """The bundle id a plugin drives: --app, else the saved one, else the plugin's default."""
        plugin = self.load(namespace)
        saved = self.saved.get(namespace)
        if self.app:
            bundle_id, source = self.app, "--app"
        elif saved:
            bundle_id, source = saved, "saved"
        else:
            bundle_id, source = plugin.bundle_id, "default"
        return {"plugin": namespace, "bundleId": bundle_id, "from": source, "default": plugin.bundle_id}

    def _covers(self, namespace, plugin, bundle_id):
        """Whether a plugin's guards cover an app: its default id, the ids it recognises as variants of itself, and
        whatever it has been pointed at."""
        variants = getattr(plugin, "variants", None)
        return (
            bundle_id == plugin.bundle_id
            or bundle_id == self.saved.get(namespace)
            or bool(self.invoked and self.invoked["plugin"] == namespace and bundle_id == self.invoked["bundleId"])
            or bool(variants and re.search(variants, bundle_id))
        )

    def guards_for(self, bundle_id):
        """The guards every plugin declares for an app. A plugin that cannot be loaded stops the action: its guards
        might have forbidden it."""
        guards = []
        for entry in self.found():
            if "shadowedBy" in entry:
                continue
            try:
                plugin = self.load(entry["namespace"])
            except Exception as err:
                raise CtlError(f"Cannot read safety guards, {entry['file']} failed to load: {err}. Fix it or pass --yes.") from None
            if self._covers(entry["namespace"], plugin, bundle_id):
                guards.extend(getattr(plugin, "guards", []))
        return guards

    def invoke(self, namespace, args, driver):
        plugin = self.load(namespace)
        command, *rest = args or ["help"]
        name = command.replace("-", "_")
        self.invoked = self.bundle_for(namespace)
        instance = plugin(AppSession(driver, self.invoked["bundleId"]))
        if not _is_method(plugin, name):
            raise CtlError(f"Plugin '{namespace}' has no method '{command}'. See: plugin.{namespace} help")
        method = getattr(instance, name)
        try:
            inspect.signature(method).bind(*rest)
        except TypeError as err:
            raise CtlError(f"plugin.{namespace} {command}: {err}. See: plugin.{namespace} help") from None
        if driver is not None:
            driver.remember(self.invoked["bundleId"])
        return method(*rest)
