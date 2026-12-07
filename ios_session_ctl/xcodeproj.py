"""`probe-package add | remove | status`: ISCProbe in an app's Xcode project.

The work is done by tools/probe-package, a Swift tool that reads and writes the project with Tuist's XcodeProj (see its
main.swift). This builds it when needed (the first time takes a minute or two) and runs it.
"""

import json
import subprocess
from pathlib import Path

from .common import CtlError

TOOL = Path(__file__).resolve().parent.parent / "tools" / "probe-package"


def _tool():
    if not (TOOL / "Package.swift").is_file():
        raise CtlError(f"No tools/probe-package beside the code ({TOOL}): install ios-session-ctl from its repository")
    built = subprocess.run(
        ["swift", "build", "-c", "release", "--package-path", str(TOOL)], capture_output=True, text=True
    )  # fmt: skip
    if built.returncode:
        lines = (built.stderr.strip() or built.stdout.strip()).splitlines()
        raise CtlError("Cannot build tools/probe-package: " + " | ".join(lines[-5:]))
    return TOOL / ".build" / "release" / "probe-package"


def probe_package(action, project, target=None, debug=("Debug",), branch=None, version=None):
    arguments = [str(_tool()), action, str(Path(project).expanduser())]
    if target:
        arguments += ["--target", target]
    for name in debug or ():
        arguments += ["--debug", name]
    if branch:
        arguments += ["--branch", branch]
    if version:
        arguments += ["--version", version]
    done = subprocess.run(arguments, capture_output=True, text=True)
    if done.returncode:
        raise CtlError(done.stderr.strip() or f"probe-package {action} failed")
    return json.loads(done.stdout)
