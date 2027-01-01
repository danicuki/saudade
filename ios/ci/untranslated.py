"""Sentences of the app that Xcode exported with no Portuguese beside them.

    python3 ios/ci/untranslated.py <pt.xliff>
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ElementTree

NAMES = {"x": "urn:oasis:names:tc:xliff:document:1.2"}
# Names and marks that are the same in every language.
SAME = {"CFBundleName", "CFBundleDisplayName", "NSHumanReadableCopyright"}


def main() -> None:
    missing, seen = [], 0
    for file in ElementTree.parse(sys.argv[1]).getroot().findall("x:file", NAMES):
        for unit in file.iterfind(".//x:trans-unit", NAMES):
            seen += 1
            target = unit.find("x:target", NAMES)
            if unit.get("id") not in SAME and (target is None or not (target.text or "").strip()):
                missing.append(f"{file.get('original')}: {unit.get('id')}")
    print(f"{seen} sentences, {len(missing)} without Portuguese", *missing, sep="\n")
    raise SystemExit(1 if missing or not seen else 0)


if __name__ == "__main__":
    main()
