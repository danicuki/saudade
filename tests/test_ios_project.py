"""The Xcode project is written by hand and opened only on a Mac: what can be checked anywhere is here."""

from __future__ import annotations

import json
import plistlib
import re
from pathlib import Path

IOS = Path(__file__).resolve().parents[1] / "ios"
PROJECT = (IOS / "Saudade.xcodeproj" / "project.pbxproj").read_text(encoding="utf-8")


def test_every_object_the_project_names_exists_once():
    made = re.findall(r"^\t\t([0-9A-F]{24})(?: /\* [^*]* \*/)? = \{", PROJECT, flags=re.M)
    assert len(made) == len(set(made)) > 30
    assert set(re.findall(r"\b[0-9A-F]{24}\b", PROJECT)) == set(made)
    scheme = (IOS / "Saudade.xcodeproj/xcshareddata/xcschemes/Saudade.xcscheme").read_text(encoding="utf-8")
    assert set(re.findall(r'BlueprintIdentifier = "([0-9A-F]{24})"', scheme)) <= set(made)
    assert PROJECT.count("{") == PROJECT.count("}") and PROJECT.count("(") == PROJECT.count(")")


def test_the_folders_and_files_it_names_are_there():
    groups = re.findall(r"isa = PBXFileSystemSynchronizedRootGroup;\n\t\t\tpath = (\w+);", PROJECT)
    assert sorted(groups) == ["App", "AppTests", "UITests"]
    for path in [*groups, "Contract", "Config/Saudade.xcconfig", "Config/Info.plist", "README.md", "SaudadeCore/Package.swift"]:
        assert (IOS / path).exists(), path


def test_nobody_s_account_and_no_package_of_others_is_in_it():
    for file in [IOS / "Saudade.xcodeproj/project.pbxproj", *IOS.glob("Config/*.xcconfig")]:
        if file.name == "Local.xcconfig":       # of the person who builds; never in git
            continue
        assert "DEVELOPMENT_TEAM" not in file.read_text(encoding="utf-8"), f"{file.name}: put your team in ios/Config/Local.xcconfig"
    assert "Config/Local.xcconfig" in (IOS / ".gitignore").read_text(encoding="utf-8")
    assert "XCRemoteSwiftPackageReference" not in PROJECT
    assert "url:" not in (IOS / "SaudadeCore" / "Package.swift").read_text(encoding="utf-8")


def test_it_may_talk_to_the_home_network_and_open_its_own_links():
    info = plistlib.loads((IOS / "Config" / "Info.plist").read_bytes())
    assert info["NSAppTransportSecurity"] == {"NSAllowsLocalNetworking": True}
    assert info["CFBundleURLTypes"][0]["CFBundleURLSchemes"] == ["saudade"]
    for key in ("NSCameraUsageDescription", "NSFaceIDUsageDescription", "NSLocalNetworkUsageDescription"):
        assert f"INFOPLIST_KEY_{key}" in PROJECT


def test_the_examples_name_only_invented_addresses():
    for file in (IOS / "Contract").glob("*.json"):
        text = json.dumps(json.loads(file.read_text(encoding="utf-8")))
        real = [found for found in re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", text) if not found.endswith(".example") and found != "example.com"]
        assert real == [], file.name
