import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


COVERED_PATHSPECS = (
    "app/*.py",
    "app/**/*.py",
    ":(exclude)app/__init__.py",
    ":(exclude)app/*/__init__.py",
    ":(exclude)app/static/**",
    ":(exclude)app/gemini_client.py",
    ":(exclude)app/vertex.py",
    ":(exclude)app/services/aims_dependencies.py",
    ":(exclude)app/memory_store.py",
)


def files_below_threshold(
    files: list[tuple[str, float]], threshold: float
) -> list[tuple[str, float]]:
    return [(path, rate) for path, rate in files if rate < threshold]


def classify_coverage(
    changed_files: list[tuple[str, str]], coverage_by_file: dict[str, float]
) -> tuple[list[tuple[str, float]], list[tuple[str, float]], list[str]]:
    modified: list[tuple[str, float]] = []
    new: list[tuple[str, float]] = []
    missing: list[str] = []

    for path, status in changed_files:
        coverage_key = path[4:] if path.startswith("app/") else path
        rate = coverage_by_file.get(coverage_key)
        if rate is None:
            missing.append(path)
        elif status == "A":
            new.append((path, rate))
        else:
            modified.append((path, rate))

    return modified, new, missing


def _changed_covered_files(base: str, head: str) -> list[tuple[str, str]]:
    output = subprocess.check_output(
        [
            "git",
            "diff",
            "--name-status",
            f"{base}...{head}",
            "--",
            *COVERED_PATHSPECS,
        ],
        text=True,
    )
    changed_files: list[tuple[str, str]] = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            status = parts[0]
            path = parts[-1]
            changed_files.append((path, status))
    return changed_files


def _read_coverage(path: Path) -> dict[str, float]:
    root = ET.parse(path).getroot()
    coverage_by_file: dict[str, float] = {}
    for class_element in root.findall(".//class"):
        filename = class_element.attrib.get("filename")
        line_rate = class_element.attrib.get("line-rate")
        if not filename or line_rate is None:
            continue
        try:
            coverage_by_file[filename] = float(line_rate)
        except ValueError:
            continue
    return coverage_by_file


def _print_file_coverage(
    label: str, files: list[tuple[str, float]], threshold: float
) -> None:
    if files:
        print(f"{label} file coverage (minimum {threshold:.1%} each):")
        for path, rate in files:
            print(f"  {path}: {rate:.1%}")
    else:
        print(f"No covered {label.lower()} files in this change")


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if len(argv) != 2:
        print("Usage: coverage_gate.py BASE_REF HEAD_REF", file=sys.stderr)
        return 2

    base, head = argv
    try:
        changed_files = _changed_covered_files(base, head)
    except subprocess.CalledProcessError as error:
        print(
            f"Could not compare coverage range {base}...{head}. "
            "Fetch the base branch or set QUALITY_BASE_REF to a local commit/ref.",
            file=sys.stderr,
        )
        return error.returncode or 1

    if not changed_files:
        print("No changed covered app Python files; skipping changed-file coverage gate.")
        return 0

    coverage_xml = Path("coverage.xml")
    if not coverage_xml.exists():
        print("coverage.xml not found", file=sys.stderr)
        return 1

    try:
        coverage_by_file = _read_coverage(coverage_xml)
    except (OSError, ET.ParseError) as error:
        print(f"Could not read coverage.xml: {error}", file=sys.stderr)
        return 1

    modified, new, missing = classify_coverage(changed_files, coverage_by_file)
    print("Changed covered files:")
    for path, status in changed_files:
        print(f"  - {path} ({status})")

    if missing:
        print("Covered files missing from coverage.xml:", file=sys.stderr)
        for path in missing:
            print(f"  - {path}", file=sys.stderr)
        return 1

    threshold_modified = float(os.environ.get("THRESHOLD_MODIFIED", "0.85"))
    threshold_new = float(os.environ.get("THRESHOLD_NEW", "0.85"))
    _print_file_coverage("Modified", modified, threshold_modified)
    _print_file_coverage("New", new, threshold_new)

    failed_modified = files_below_threshold(modified, threshold_modified)
    failed_new = files_below_threshold(new, threshold_new)
    if failed_modified or failed_new:
        if failed_modified:
            print("Modified files below per-file coverage threshold:", file=sys.stderr)
            for path, rate in failed_modified:
                print(
                    f"  {path}: {rate:.1%} < {threshold_modified:.1%}",
                    file=sys.stderr,
                )
        if failed_new:
            print("New files below per-file coverage threshold:", file=sys.stderr)
            for path, rate in failed_new:
                print(f"  {path}: {rate:.1%} < {threshold_new:.1%}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())