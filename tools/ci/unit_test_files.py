"""Print the unit test files that `pytest` collects (pyproject.toml's testpaths and python_files),
one per line in name order, so that continuous integration can split them between jobs."""

import fnmatch
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def unit_test_files():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]
    options = config["ini_options"]
    return sorted(
        path.relative_to(ROOT).as_posix()
        for testpath in options["testpaths"]
        for path in (ROOT / testpath).rglob("*.py")
        if any(fnmatch.fnmatch(path.name, pattern) for pattern in options["python_files"])
    )


if __name__ == "__main__":
    print("\n".join(unit_test_files()))
