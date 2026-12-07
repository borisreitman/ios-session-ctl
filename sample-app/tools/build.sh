#!/usr/bin/env bash
# Build the sample app for a registered simulator or device, and install it there.
#
#   sample-app/tools/build.sh <nickname>
#
# Its bundle id is the runner's prefix and ".sample": ios-session-ctl.local.sample on a simulator,
# ios-session-ctl.<team ID>.sample on a device, signed with the device's team (see `register-device --team`).
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
NICK="${1:?usage: build.sh <nickname>}"
PY="$ROOT/.venv/bin/python"

# udid, kind, bundle prefix and team (empty for a simulator), from the tool's own configuration.
read -r UDID KIND PREFIX TEAM < <("$PY" - "$NICK" <<'EOF'
import sys
from ios_session_ctl.devices import Devices, bundle_prefix, team_for
from ios_session_ctl.common import CtlError
name = sys.argv[1]
device = Devices().load().get(name)
if not device:
    sys.exit(f"{name} is not registered; see `ios-session-ctl registered-devices`")
try:
    team = team_for(device) if device["kind"] == "device" else "-"
    print(device["udid"], device["kind"], bundle_prefix(device), team)
except CtlError as err:
    sys.exit(str(err))
EOF
)

DERIVED="${IOS_SESSION_CTL_CACHE_DIR:-$HOME/.cache/ios-session-ctl}/sample/$UDID"
ARGS=(-project "$HERE/SampleApp.xcodeproj" -scheme SampleApp -derivedDataPath "$DERIVED" "ISC_BUNDLE_PREFIX=$PREFIX")
if [ "$KIND" = simulator ]; then
    ARGS+=(-destination "platform=iOS Simulator,id=$UDID")
    PRODUCTS="$DERIVED/Build/Products/Debug-iphonesimulator"
else
    ARGS+=(-destination "id=$UDID" -allowProvisioningUpdates "DEVELOPMENT_TEAM=$TEAM")
    PRODUCTS="$DERIVED/Build/Products/Debug-iphoneos"
fi

# The first build for a team can fail to find the profile Xcode has just made; the second finds it.
xcodebuild build "${ARGS[@]}" -quiet || xcodebuild build "${ARGS[@]}" -quiet
"$ROOT/.venv/bin/ios-session-ctl" -d "$NICK" install "$PRODUCTS/SampleApp.app"
echo "bundle id: $PREFIX.sample"
