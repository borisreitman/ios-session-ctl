"""What every module needs: the error type, the configuration and cache folders, running programs."""

import json
import os
import subprocess
from pathlib import Path


class CtlError(Exception):
    """An error to report as {"error": ...}. `exit_code` 124 means a timeout."""

    def __init__(self, message, exit_code=1):
        super().__init__(message)
        self.exit_code = exit_code


class Locked(CtlError):
    """The device is locked: waiting would not help."""


def config_directory(env=None):
    env = os.environ if env is None else env
    return Path(env.get("IOS_SESSION_CTL_CONFIG_DIR") or Path.home() / ".config" / "ios-session-ctl")


def cache_directory(env=None):
    env = os.environ if env is None else env
    return Path(env.get("IOS_SESSION_CTL_CACHE_DIR") or Path.home() / ".cache" / "ios-session-ctl")


def load_config(env=None):
    """config.json: the plugin path, plugins' bundle ids, and the defaults for signing the runner."""
    file = config_directory(env) / "config.json"
    try:
        config = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    except ValueError as err:
        raise CtlError(f"Cannot read {file}: {err}") from None
    config.setdefault("pluginDirs", [])
    config.setdefault("bundleIds", {})  # plugin name -> the bundle id to drive instead of its default
    return config


def save_config(config, env=None):
    directory = config_directory(env)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text(f"{json.dumps(config, indent=2, ensure_ascii=False)}\n", encoding="utf-8")


def write_private(path, text):
    """Write a file only its owner can read."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)


def run(args, timeout=120, check=True, input=None):
    """Run a program and return its output. A failure, with `check`, is a CtlError saying what it printed."""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input)
    except FileNotFoundError:
        raise CtlError(f"{args[0]} not found. Install Xcode and run `xcode-select --install`.") from None
    except subprocess.TimeoutExpired:
        raise CtlError(f"{' '.join(args[:4])} ... did not finish in {timeout} s", exit_code=124) from None
    if check and done.returncode != 0:
        said = (done.stderr.strip() or done.stdout.strip()).split("\n")
        raise CtlError(f"{' '.join(args[:4])} ... failed: {' '.join(said[-6:])[:1500]}")
    return done.stdout
