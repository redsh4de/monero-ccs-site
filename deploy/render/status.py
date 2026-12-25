"""Write status.json, the record of what a render used.

Usage:
  status.py write <input-dir> <version> <commit>  print status.json
  status.py mrs <input-dir>                       print the merge request snapshot,
                                                  without the vote counts

<input-dir> is the render's input folder, which render/README.md describes.

Exit: 0 done, 2 usage.
"""

import json
import sys
from pathlib import Path

# python3 -I leaves this folder off the import path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from inputs import read_merge_requests


def canonical(value: object) -> str:
    """Return JSON that is the same for equal values."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def main(argv: list[str]) -> int:
    match argv:
        case ["write", input_dir, version, commit]:
            status = {
                "release": int(version),
                "commit": commit,
                "merge_requests": read_merge_requests(Path(input_dir) / "mr"),
            }
            print(canonical(status))
        case ["mrs", input_dir]:
            # votes change between fetches, so the monitor compares only the rest
            mrs = read_merge_requests(Path(input_dir) / "mr")
            for mr in mrs:
                del mr["upvotes"], mr["downvotes"]
            print(canonical(mrs))
        case _:
            print(__doc__, file=sys.stderr, end="")
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
