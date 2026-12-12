import os
import shutil
import sys
from pathlib import Path

root = Path(os.environ["FAKE_GCS"])


def local(path: str) -> Path:
    return root / path[len("gs://"):] if path.startswith("gs://") else Path(path)


if sys.argv[1:3] == ["config", "get-value"]:
    print("someone@gmail.com")
    sys.exit(0)
if os.environ.get("FAKE_GCS_ERROR"):
    print(os.environ["FAKE_GCS_ERROR"], file=sys.stderr)
    sys.exit(1)
args = [a for a in sys.argv[1:] if a not in ("storage", "-r")]
source, dest = local(args[1]), local(args[2])
if not source.exists():
    sys.exit(1)
if source.is_dir():
    shutil.copytree(source, dest / source.name, dirs_exist_ok=True)
else:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, dest)
