"""Stage versioned third-party notices next to the executable."""

from importlib.metadata import distribution
import json
from pathlib import Path
import shutil
import sys

RUNTIME = ["numpy", "scipy", "pandas", "python-dateutil", "tzdata", "websockets", "pyinstaller"]
target = Path(sys.argv[1])
notices = target / "ThirdPartyNotices"
notices.mkdir(exist_ok=True)
versions = {}
for name in RUNTIME:
    dist = distribution(name)
    versions[name] = dist.version
    files = 0
    for file in dist.files or []:
        if not file.parts or not file.parts[0].endswith(".dist-info") or len(file.parts) < 2:
            continue
        relative = Path(*file.parts[1:])
        if relative.parts[0].lower() == "licenses" or relative.name.lower().startswith(("license", "notice", "copying")):
            output = notices / name / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file.locate(), output)
            files += 1
    if not files:
        raise RuntimeError(f"No license metadata found for {name}")
shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", notices / "python-LICENSE.txt")
(target / "runtime-versions.json").write_text(
    json.dumps({"python": sys.version.split()[0], **versions}, indent=2) + "\n", encoding="utf-8")
