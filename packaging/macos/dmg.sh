#!/bin/sh
# The macOS disk image: the app beside a shortcut to Applications, to drag one onto the other.
# Run from the repository root after PyInstaller:  sh packaging/macos/dmg.sh <version> <arch>
#
# The app is signed "ad hoc" (no certificate): enough for macOS to run it, not enough for
# Gatekeeper to open it without asking. docs/INSTALL.md tells the user how to allow it, and
# docs/DESKTOP.md what a Developer ID would change.
set -e
version=$1
arch=$2
stage=build/dmg
rm -rf "$stage"
mkdir -p "$stage"
ditto dist/Saudade.app "$stage/Saudade.app"
codesign --force --deep --sign - "$stage/Saudade.app"
codesign --verify --deep --strict "$stage/Saudade.app"
ln -s /Applications "$stage/Applications"
out="dist/Saudade-$version-macos-$arch.dmg"
rm -f "$out"
hdiutil create -volname "Saudade" -srcfolder "$stage" -ov -format UDZO "$out" >/dev/null
echo "$out"
