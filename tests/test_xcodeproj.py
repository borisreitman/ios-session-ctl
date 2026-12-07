"""probe-package on a small project file, as Xcode writes one. Needs macOS, with Swift to build tools/probe-package
(the first run builds it, which takes a minute or two)."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ios_session_ctl.common import CtlError
from ios_session_ctl.xcodeproj import probe_package

PROJECT = """// !$*UTF8*$!
{
	archiveVersion = 1;
	classes = {
	};
	objectVersion = 56;
	objects = {

/* Begin PBXBuildFile section */
		AA0000000000000000000001 /* App.swift in Sources */ = {isa = PBXBuildFile; fileRef = AA0000000000000000000002 /* App.swift */; };
/* End PBXBuildFile section */

/* Begin PBXFileReference section */
		AA0000000000000000000002 /* App.swift */ = {isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = App.swift; sourceTree = "<group>"; };
/* End PBXFileReference section */

/* Begin PBXFrameworksBuildPhase section */
		AA0000000000000000000003 /* Frameworks */ = {
			isa = PBXFrameworksBuildPhase;
			buildActionMask = 2147483647;
			files = (
			);
			runOnlyForDeploymentPostprocessing = 0;
		};
/* End PBXFrameworksBuildPhase section */

/* Begin PBXGroup section */
		AA0000000000000000000004 = {
			isa = PBXGroup;
			children = (
				AA0000000000000000000002 /* App.swift */,
			);
			sourceTree = "<group>";
		};
/* End PBXGroup section */

/* Begin PBXNativeTarget section */
		AA0000000000000000000005 /* App */ = {
			isa = PBXNativeTarget;
			buildConfigurationList = AA0000000000000000000009 /* Build configuration list for PBXNativeTarget "App" */;
			buildPhases = (
				AA0000000000000000000006 /* Sources */,
				AA0000000000000000000003 /* Frameworks */,
			);
			buildRules = (
			);
			dependencies = (
			);
			name = App;
			productName = App;
			productType = "com.apple.product-type.application";
		};
/* End PBXNativeTarget section */

/* Begin PBXProject section */
		AA0000000000000000000007 /* Project object */ = {
			isa = PBXProject;
			attributes = {
				BuildIndependentTargetsInParallel = 1;
				LastSwiftUpdateCheck = 1500;
				LastUpgradeCheck = 1500;
				TargetAttributes = {
					AA0000000000000000000005 = {
						CreatedOnToolsVersion = 15.0;
					};
				};
			};
			buildConfigurationList = AA000000000000000000000C /* Build configuration list for PBXProject "App" */;
			compatibilityVersion = "Xcode 14.0";
			developmentRegion = en;
			hasScannedForEncodings = 0;
			knownRegions = (
				en,
				Base,
			);
			mainGroup = AA0000000000000000000004;
			projectDirPath = "";
			projectRoot = "";
			targets = (
				AA0000000000000000000005 /* App */,
			);
		};
/* End PBXProject section */

/* Begin PBXSourcesBuildPhase section */
		AA0000000000000000000006 /* Sources */ = {
			isa = PBXSourcesBuildPhase;
			buildActionMask = 2147483647;
			files = (
				AA0000000000000000000001 /* App.swift in Sources */,
			);
			runOnlyForDeploymentPostprocessing = 0;
		};
/* End PBXSourcesBuildPhase section */

/* Begin XCBuildConfiguration section */
		AA000000000000000000000A /* Debug */ = {
			isa = XCBuildConfiguration;
			buildSettings = {
				PRODUCT_NAME = App;
				SWIFT_ACTIVE_COMPILATION_CONDITIONS = DEBUG;
			};
			name = Debug;
		};
		AA000000000000000000000B /* Release */ = {
			isa = XCBuildConfiguration;
			buildSettings = {
				EXCLUDED_SOURCE_FILE_NAMES = Notes.txt;
				PRODUCT_NAME = App;
			};
			name = Release;
		};
		AA000000000000000000000D /* Debug */ = {
			isa = XCBuildConfiguration;
			buildSettings = {
			};
			name = Debug;
		};
		AA000000000000000000000E /* Release */ = {
			isa = XCBuildConfiguration;
			buildSettings = {
			};
			name = Release;
		};
/* End XCBuildConfiguration section */

/* Begin XCConfigurationList section */
		AA0000000000000000000009 /* Build configuration list for PBXNativeTarget "App" */ = {
			isa = XCConfigurationList;
			buildConfigurations = (
				AA000000000000000000000A /* Debug */,
				AA000000000000000000000B /* Release */,
			);
			defaultConfigurationIsVisible = 0;
			defaultConfigurationName = Release;
		};
		AA000000000000000000000C /* Build configuration list for PBXProject "App" */ = {
			isa = XCConfigurationList;
			buildConfigurations = (
				AA000000000000000000000D /* Debug */,
				AA000000000000000000000E /* Release */,
			);
			defaultConfigurationIsVisible = 0;
			defaultConfigurationName = Release;
		};
/* End XCConfigurationList section */
	};
	rootObject = AA0000000000000000000007 /* Project object */;
}
"""

RESOLVED = {
    "originHash": "x",
    "pins": [
        {"identity": "other", "kind": "remoteSourceControl", "location": "https://github.com/a/other",
         "state": {"revision": "1", "version": "1.0.0"}},
        {"identity": "ios-session-ctl", "kind": "remoteSourceControl",
         "location": "https://github.com/borisreitman/ios-session-ctl.git", "state": {"branch": "main", "revision": "2"}},
    ],
    "version": 3,
}  # fmt: skip


def objects(project):
    done = subprocess.run(["plutil", "-convert", "json", "-o", "-", str(project / "project.pbxproj")],
                          capture_output=True, text=True, check=True)  # fmt: skip
    return json.loads(done.stdout)["objects"]


@unittest.skipUnless(shutil.which("plutil") and shutil.which("swift"), "needs macOS, with Swift")
def phase_product(found, phase):
    return found[phase["files"][0]]["productRef"]


class ProbePackageTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.project = Path(self.directory.name) / "App.xcodeproj"
        self.project.mkdir()
        self.pbxproj = self.project / "project.pbxproj"
        self.pbxproj.write_text(PROJECT, encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def settings(self, config_id):
        return objects(self.project)[config_id]["buildSettings"]

    def test_add_links_it_in_debug_alone(self):
        before = probe_package("status", self.project)
        self.assertFalse(before["package"] or before["linked"])
        status = probe_package("add", self.project)
        self.assertTrue(status["package"] and status["linked"])
        self.assertEqual(status["probeIn"], ["Debug"])
        self.assertEqual(status["probeOutOf"], ["Release"])
        self.assertEqual(status["flag"], {"ISCPROBE": ["Debug"]})
        self.assertEqual(status["requirement"], {"kind": "branch", "branch": "main"})
        self.assertEqual(self.settings("AA000000000000000000000A")["SWIFT_ACTIVE_COMPILATION_CONDITIONS"], "DEBUG ISCPROBE")
        # A value already set is kept, with ISCProbe.o beside it.
        self.assertEqual(self.settings("AA000000000000000000000B")["EXCLUDED_SOURCE_FILE_NAMES"], "Notes.txt ISCProbe.o")
        found = objects(self.project)
        phase = found["AA0000000000000000000003"]
        self.assertEqual(len(phase["files"]), 1)
        product = found[found[phase["files"][0]]["productRef"]]
        self.assertEqual(product["productName"], "ISCProbe")
        self.assertEqual(found[product["package"]]["repositoryURL"], "https://github.com/borisreitman/ios-session-ctl")
        self.assertEqual(found["AA0000000000000000000005"]["packageProductDependencies"], [phase_product(found, phase)])

    def test_add_twice_changes_nothing(self):
        probe_package("add", self.project)
        once = self.pbxproj.read_text()
        probe_package("add", self.project)
        self.assertEqual(self.pbxproj.read_text(), once)

    def test_remove_gives_back_the_same_file(self):
        resolved = self.project / "project.xcworkspace" / "xcshareddata" / "swiftpm" / "Package.resolved"
        resolved.parent.mkdir(parents=True)
        resolved.write_text(json.dumps(RESOLVED, indent=2))
        probe_package("add", self.project, version="1.0.0")
        result = probe_package("remove", self.project)
        self.assertTrue(result["removed"] and result["unpinned"])
        self.assertEqual(self.pbxproj.read_text(), PROJECT)
        self.assertEqual([p["identity"] for p in json.loads(resolved.read_text())["pins"]], ["other"])
        for text in (self.pbxproj.read_text(), resolved.read_text()):
            for mention in ("ISCProbe", "ISCPROBE", "ios-session-ctl"):
                self.assertNotIn(mention, text)

    def test_remove_refuses_to_leave_a_mention(self):
        probe_package("add", self.project)
        # A mention of the probe that `remove` does not know to take out.
        text = self.pbxproj.read_text().replace(
            "\t\t\t\tPRODUCT_NAME = App;\n\t\t\t\tSWIFT_ACTIVE",
            "\t\t\t\tOTHER_SWIFT_FLAGS = \"-DISCPROBE\";\n\t\t\t\tPRODUCT_NAME = App;\n\t\t\t\tSWIFT_ACTIVE",
        )
        self.assertIn("-DISCPROBE", text)
        self.pbxproj.write_text(text)
        with self.assertRaisesRegex(CtlError, r"would still mention the probe, at line \d+: OTHER_SWIFT_FLAGS"):
            probe_package("remove", self.project)
        self.assertEqual(self.pbxproj.read_text(), text)

    def test_target_and_configurations_are_checked(self):
        with self.assertRaisesRegex(CtlError, "no target named Nope"):
            probe_package("add", self.project, target="Nope")
        with self.assertRaisesRegex(CtlError, "no configuration Staging"):
            probe_package("add", self.project, debug=["Staging"])
        self.assertEqual(self.pbxproj.read_text(), PROJECT)


if __name__ == "__main__":
    unittest.main()
