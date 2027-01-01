"""Names the pictures `xcrun xcresulttool export attachments` took out of a test result.

    python3 ios/ci/shots.py <exported folder> <folder of the pictures> <phone>
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path


def main() -> None:
    exported, out, phone = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    out.mkdir(parents=True, exist_ok=True)
    count = 0
    for test in json.loads((exported / "manifest.json").read_text(encoding="utf-8")):
        for item in test.get("attachments", []):
            file = exported / item["exportedFileName"]
            # "light_01-home_0_<id>.png": Xcode puts a number and an id after the name of the test.
            name = re.sub(r"_\d+_[0-9A-Fa-f-]{36}(?=\.\w+$)", "", item.get("suggestedHumanReadableName") or file.name)
            if file.suffix.lower() in (".png", ".heic", ".jpg", ".jpeg") and re.match(r"[a-z-]+_\d\d-", name):
                shutil.copy(file, out / f"{phone}_{name}")
                count += 1
    print(f"{phone}: {count} pictures")


if __name__ == "__main__":
    main()
