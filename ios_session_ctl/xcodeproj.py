"""Add ISCProbe to an app's Xcode project, or take it out: `probe-package add | remove | status`.

`add` does what one would do by hand in Xcode, and one thing Xcode cannot: the package, by this repository's URL; its
ISCProbe product, linked into the app target; and, in every configuration of that target but Debug, ISCProbe.o
excluded from the link (EXCLUDED_SOURCE_FILE_NAMES), so that Release builds hold none of it. Xcode itself links a
package product in every configuration. In the Debug configuration, it adds the compilation condition ISCPROBE, for
the app's own calls: inside `#if ISCPROBE`, they are compiled only while the probe is in the project and only in Debug.
(Not `canImport(ISCProbe)`: a build folder keeps the module after the package is gone, and the link then fails.)
`remove` takes all of it out again, and the package's pin in Package.resolved.

The project is read with plutil, and written by editing its text where it must change, so the rest of the file stays
as Xcode wrote it.
"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .common import CtlError

URL = "https://github.com/borisreitman/ios-session-ctl"
PRODUCT = "ISCProbe"
EXCLUDED = "ISCProbe.o"
SETTING = "EXCLUDED_SOURCE_FILE_NAMES"
FLAG = "ISCPROBE"
CONDITIONS = "SWIFT_ACTIVE_COMPILATION_CONDITIONS"


def _same_url(url):
    url = (url or "").strip().lower().rstrip("/")
    return url.removesuffix(".git") == URL.lower()


class Project:
    def __init__(self, path):
        given = Path(path).expanduser()
        self.pbxproj = given / "project.pbxproj" if given.suffix == ".xcodeproj" else given
        if self.pbxproj.name != "project.pbxproj" or not self.pbxproj.is_file():
            raise CtlError(f"No Xcode project at {path} (give the .xcodeproj)")
        self.resolved = self.pbxproj.parent / "project.xcworkspace" / "xcshareddata" / "swiftpm" / "Package.resolved"
        self.text = self.pbxproj.read_text(encoding="utf-8")
        self._parse()

    def _parse(self):
        data = _plist(self.text)
        self.objects = data["objects"]
        self.root = data["rootObject"]

    # ---- what is there ---------------------------------------------------------------------------------------

    def _of(self, isa):
        return {i: o for i, o in self.objects.items() if o.get("isa") == isa}

    def target(self, name=None):
        targets = [(i, self.objects[i]) for i in self.objects[self.root].get("targets", [])]
        targets = [(i, t) for i, t in targets if t.get("isa") == "PBXNativeTarget"]
        if name:
            found = [(i, t) for i, t in targets if t.get("name") == name]
        else:
            found = [(i, t) for i, t in targets if t.get("productType") == "com.apple.product-type.application"]
        if len(found) != 1:
            names = ", ".join(t.get("name", "?") for _, t in targets)
            what = f"no target named {name}" if name else f"{len(found)} app targets"
            raise CtlError(f"{self.pbxproj.parent.name}: {what}. Choose one with --target: {names}")
        return found[0]

    def packages(self):
        """Our package references, by id."""
        return [i for i, o in self._of("XCRemoteSwiftPackageReference").items() if _same_url(o.get("repositoryURL"))]

    def products(self):
        """The ISCProbe product dependencies on our package, by id."""
        ours = set(self.packages())
        return [
            i for i, o in self._of("XCSwiftPackageProductDependency").items()
            if o.get("package") in ours and o.get("productName") == PRODUCT
        ]  # fmt: skip

    def build_files(self):
        ours = set(self.products())
        return [i for i, o in self._of("PBXBuildFile").items() if o.get("productRef") in ours]

    def configurations(self, target):
        listed = self.objects[target["buildConfigurationList"]]["buildConfigurations"]
        return [(i, self.objects[i]) for i in listed]

    def status(self, target_name=None):
        target_id, target = self.target(target_name)
        products = set(self.products())
        linked = bool(products & set(target.get("packageProductDependencies", [])))
        excluded, included, flagged = [], [], []
        for _, config in self.configurations(target):
            settings = config.get("buildSettings", {})
            (excluded if EXCLUDED in _values(settings.get(SETTING)) else included).append(config["name"])
            if FLAG in _values(settings.get(CONDITIONS)):
                flagged.append(config["name"])
        package = self.packages()
        requirement = self.objects[package[0]].get("requirement") if package else None
        return {
            "project": str(self.pbxproj.parent),
            "target": target["name"],
            "package": bool(package),
            "requirement": requirement,
            "linked": linked,
            "probeIn": included if linked else [],
            "probeOutOf": excluded,
            "flag": {FLAG: flagged},
        }

    # ---- changes ---------------------------------------------------------------------------------------------

    def _new_id(self, role, seed):
        for n in range(100):
            made = hashlib.md5(f"ISCProbe {role} {seed} {n}".encode()).hexdigest()[:24].upper()
            if made not in self.objects and made not in self.text:
                return made
        raise CtlError("Cannot make a new object id")

    def add(self, target_name=None, debug=("Debug",), branch=None, version=None):
        target_id, target = self.target(target_name)
        names = [c["name"] for _, c in self.configurations(target)]
        missing = [d for d in debug if d not in names]
        if missing:
            raise CtlError(f"{target['name']} has no configuration {', '.join(missing)}; it has {', '.join(names)}")
        if version:
            requirement = f"\t\t\t\tkind = upToNextMajorVersion;\n\t\t\t\tminimumVersion = {version};\n"
        else:
            requirement = f"\t\t\t\tbranch = {_quoted(branch or 'main')};\n\t\t\t\tkind = branch;\n"

        package = (self.packages() or [None])[0]
        if not package:
            package = self._new_id("package", self.root)
            self._section("XCRemoteSwiftPackageReference", (
                f'\t\t{package} /* XCRemoteSwiftPackageReference "ios-session-ctl" */ = {{\n'
                "\t\t\tisa = XCRemoteSwiftPackageReference;\n"
                f'\t\t\trepositoryURL = "{URL}";\n'
                f"\t\t\trequirement = {{\n{requirement}\t\t\t}};\n"
                "\t\t};\n"
            ))  # fmt: skip
            self._list_add(self.root, "packageReferences",
                           f'{package} /* XCRemoteSwiftPackageReference "ios-session-ctl" */')  # fmt: skip

        product = next((p for p in self.products() if p in target.get("packageProductDependencies", [])), None)
        if not product:
            product = self._new_id("product", target_id)
            self._section("XCSwiftPackageProductDependency", (
                f"\t\t{product} /* {PRODUCT} */ = {{\n"
                "\t\t\tisa = XCSwiftPackageProductDependency;\n"
                f'\t\t\tpackage = {package} /* XCRemoteSwiftPackageReference "ios-session-ctl" */;\n'
                f"\t\t\tproductName = {PRODUCT};\n"
                "\t\t};\n"
            ))  # fmt: skip
            self._list_add(target_id, "packageProductDependencies", f"{product} /* {PRODUCT} */")
            self._reparse()

        phase = next((p for p in target.get("buildPhases", [])
                      if self.objects[p].get("isa") == "PBXFrameworksBuildPhase"), None)  # fmt: skip
        if not phase:
            raise CtlError(f"{target['name']} has no Frameworks build phase (Link Binary With Libraries)")
        if not any(self.objects.get(f, {}).get("productRef") == product for f in self.objects[phase].get("files", [])):
            build_file = self._new_id("build file", target_id)
            self._section("PBXBuildFile", (
                f"\t\t{build_file} /* {PRODUCT} in Frameworks */ = {{isa = PBXBuildFile; "
                f"productRef = {product} /* {PRODUCT} */; }};\n"
            ))  # fmt: skip
            self._list_add(phase, "files", f"{build_file} /* {PRODUCT} in Frameworks */")

        for config_id, config in self.configurations(target):
            if config["name"] in debug:
                self._setting_add(config_id, CONDITIONS, FLAG, f'"$(inherited) {FLAG}"')
            else:
                self._setting_add(config_id, SETTING, EXCLUDED, EXCLUDED)
        self._write()
        return self.status(target["name"])

    def remove(self):
        """From every target, then the package itself."""
        doomed = self.build_files() + self.products() + self.packages()
        for object_id in doomed:
            self._list_remove(object_id)
            self._object_remove(object_id)
        for config_id in self._of("XCBuildConfiguration"):
            self._setting_remove(config_id, SETTING, EXCLUDED)
            self._setting_remove(config_id, CONDITIONS, FLAG)
        empty = r"\n\n/\* Begin (\w+) section \*/\n/\* End \1 section \*/\n"
        while re.search(empty, self.text):  # one after another, as sections `add` made at the end are
            self.text = re.sub(empty, "\n", self.text)
        # Lists `add` made, now empty. (An empty list means the same as none.)
        self.text = re.sub(r"\n\t\t\t(packageProductDependencies|packageReferences) = \(\n\t\t\t\);(?=\n)", "", self.text)
        self._write()
        pins = self._unpin()
        return {"project": str(self.pbxproj.parent), "removed": bool(doomed), "unpinned": pins}

    # ---- editing the text ------------------------------------------------------------------------------------

    def _reparse(self):
        self._parse()

    def _block(self, object_id):
        """Where an object's multi-line definition is in the text: (start, end)."""
        match = re.search(rf"^\t\t{object_id} (?:/\*.*?\*/ )?= \{{\n", self.text, re.M)
        if not match:
            raise CtlError(f"Cannot find object {object_id} in the project file")
        end = self.text.index("\n\t\t};\n", match.end() - 1) + len("\n\t\t};\n")
        return match.start(), end

    def _section(self, isa, entry):
        begin = f"/* Begin {isa} section */\n"
        if begin in self.text:
            at = self.text.index(begin) + len(begin)
        else:
            end = "\t};\n\trootObject = "
            if end not in self.text:
                raise CtlError("Cannot find the end of the project file's objects")
            at = self.text.index(end)
            entry = f"\n{begin}{entry}/* End {isa} section */\n"
        self.text = self.text[:at] + entry + self.text[at:]

    def _list_add(self, owner, key, item):
        start, end = self._block(owner)
        block = self.text[start:end]
        head = f"\n\t\t\t{key} = (\n"
        if head in block:
            at = start + block.index(head) + len(head)
            insert = f"\t\t\t\t{item},\n"
        else:
            isa = re.search(r"\n\t\t\tisa = \w+;\n", block)
            at = start + isa.end()
            insert = f"\t\t\t{key} = (\n\t\t\t\t{item},\n\t\t\t);\n"
        self.text = self.text[:at] + insert + self.text[at:]

    def _list_remove(self, object_id):
        self.text = re.sub(rf"^\t+{object_id} /\*[^\n]*?\*/,\n", "", self.text, flags=re.M)
        self.text = re.sub(rf"^\t+{object_id},\n", "", self.text, flags=re.M)

    def _object_remove(self, object_id):
        one_line = re.search(rf"^\t\t{object_id} (?:/\*.*?\*/ )?= \{{[^\n]*\}};\n", self.text, re.M)
        if one_line:
            self.text = self.text[:one_line.start()] + self.text[one_line.end():]
            return
        start, end = self._block(object_id)
        self.text = self.text[:start] + self.text[end:]

    def _settings(self, config_id):
        start, end = self._block(config_id)
        head = "\n\t\t\tbuildSettings = {\n"
        block = self.text[start:end]
        if head not in block:
            raise CtlError(f"Configuration {config_id} has no build settings")
        inner = start + block.index(head) + len(head)
        close = self.text.index("\n\t\t\t};\n", inner - 1) + 1
        return inner, close

    def _setting_add(self, config_id, name, token, fresh):
        """Add `token` to a list setting of one configuration; where it is not set there, set it to `fresh`."""
        inner, close = self._settings(config_id)
        settings = self.text[inner:close]
        single = re.search(rf"^\t\t\t\t{name} = ([^(\n][^\n]*);\n", settings, re.M)
        listed = re.search(rf"^\t\t\t\t{name} = \(\n(.*?)\t\t\t\t\);\n", settings, re.M | re.S)
        if single:
            values = _values(_unquoted(single.group(1)))
            if token in values:
                return
            new = f"\t\t\t\t{name} = {_quoted(' '.join(values + [token]))};\n"
            self.text = self.text[:inner + single.start()] + new + self.text[inner + single.end():]
        elif listed:
            if token in [_unquoted(v.strip().rstrip(",")) for v in listed.group(1).splitlines()]:
                return
            at = inner + listed.end(1)
            self.text = self.text[:at] + f"\t\t\t\t\t{_quoted(token)},\n" + self.text[at:]
        else:
            # Kept in alphabetical order, as Xcode writes them.
            names = list(re.finditer(r"^\t\t\t\t(\S+) = ", settings, re.M))
            after = next((m for m in names if _unquoted(m.group(1)) > name), None)
            at = inner + (after.start() if after else len(settings))
            self.text = self.text[:at] + f"\t\t\t\t{name} = {fresh};\n" + self.text[at:]

    def _setting_remove(self, config_id, name, token):
        """Take `token` out of a list setting; if nothing, or only $(inherited), is left, the setting goes."""
        inner, close = self._settings(config_id)
        settings = self.text[inner:close]
        single = re.search(rf"^\t\t\t\t{name} = ([^(\n][^\n]*);\n", settings, re.M)
        listed = re.search(rf"^\t\t\t\t{name} = \(\n(.*?)\t\t\t\t\);\n", settings, re.M | re.S)
        if single:
            values = _values(_unquoted(single.group(1)))
            if token not in values:
                return
            left = [v for v in values if v != token]
            new = "" if left in ([], ["$(inherited)"]) else f"\t\t\t\t{name} = {_quoted(' '.join(left))};\n"
            self.text = self.text[:inner + single.start()] + new + self.text[inner + single.end():]
        elif listed:
            lines = listed.group(1).splitlines(keepends=True)
            left = [line for line in lines if _unquoted(line.strip().rstrip(",")) != token]
            if len(left) == len(lines):
                return
            kept = [_unquoted(line.strip().rstrip(",")) for line in left]
            new = "" if kept in ([], ["$(inherited)"]) else f"\t\t\t\t{name} = (\n{''.join(left)}\t\t\t\t);\n"
            self.text = self.text[:inner + listed.start()] + new + self.text[inner + listed.end():]

    def _write(self):
        _plist(self.text)  # refuses to write a file Xcode could not read
        fd, temp = tempfile.mkstemp(dir=self.pbxproj.parent, prefix=".project.pbxproj.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(self.text)
        os.chmod(temp, self.pbxproj.stat().st_mode & 0o777)
        os.replace(temp, self.pbxproj)
        self._parse()

    def _unpin(self):
        if not self.resolved.is_file():
            return False
        data = json.loads(self.resolved.read_text(encoding="utf-8"))
        pins = data.get("pins", [])
        kept = [p for p in pins if not _same_url(p.get("location"))]
        if len(kept) == len(pins):
            return False
        data["pins"] = kept
        self.resolved.write_text(json.dumps(data, indent=2, separators=(",", " : ")) + "\n", encoding="utf-8")
        return True


def _values(value):
    """A list setting's values, as plutil gives it: a list, or a string of them separated by spaces."""
    if isinstance(value, list):
        return [str(v) for v in value]
    return str(value or "").split()


def _unquoted(value):
    value = value.strip()
    return json.loads(value) if value.startswith('"') and value.endswith('"') else value


def _quoted(value):
    return value if re.fullmatch(r"[\w./$()-]+", value) else json.dumps(value)


def _plist(text):
    """The project as JSON, through plutil, which reads Xcode's old-style property lists."""
    with tempfile.NamedTemporaryFile("w", suffix=".pbxproj", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        done = subprocess.run(["plutil", "-convert", "json", "-o", "-", f.name], capture_output=True, text=True)
    if done.returncode:
        raise CtlError(f"The project file does not read as a property list: {done.stderr.strip() or done.stdout.strip()}")
    return json.loads(done.stdout)


def probe_package(action, project, target=None, debug=("Debug",), branch=None, version=None):
    p = Project(project)
    if action == "status":
        return p.status(target)
    if action == "add":
        return p.add(target, debug=tuple(debug), branch=branch, version=version)
    if action == "remove":
        return p.remove()
    raise CtlError(f"Unknown action: {action}")
