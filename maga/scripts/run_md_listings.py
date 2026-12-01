#!/usr/bin/env python3
"""Run trusted Python fences in Markdown and add execution-result images.

Install dependencies from requirements-listings.txt before running this script.
The AST checks are guardrails, not a security sandbox; execute trusted listings only.
"""

from __future__ import annotations

import argparse
import ast
import html
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
IMAGE_DIR = ROOT / "images" / "listings"
EXCLUDED_DIRS = {".git", ".venv", "venv", "__pycache__", "images"}
PYTHON_FENCE = re.compile(r"(?ms)^```(?:python|py)\s*\n(.*?)^```\s*$")
RESULT_MARKER = re.compile(
    r"(?:\r?\n)*<!-- md-listing-results:start -->.*?"
    r"<!-- md-listing-results:end -->(?:\r?\n)?",
    re.DOTALL,
)
ALLOWED_IMPORTS = {
    "json",
    "matplotlib.pyplot",
    "numpy",
    "momwire",
    "momwire.deck",
}
BLOCKED_CALLS = {
    "__import__",
    "breakpoint",
    "compile",
    "delattr",
    "eval",
    "exec",
    "getattr",
    "globals",
    "input",
    "locals",
    "open",
    "setattr",
    "vars",
}
MAX_OUTPUT_CHARS = 40_000
TIMEOUT_SECONDS = 60


def dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else None
    return None


def validate_code(code: str, filename: str) -> None:
    tree = ast.parse(code, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
            if any(name not in ALLOWED_IMPORTS for name in names):
                raise ValueError(f"{filename}: import is not allowlisted: {names}")
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_IMPORTS:
                raise ValueError(
                    f"{filename}: import is not allowlisted: {node.module}"
                )
        elif isinstance(node, ast.Name) and node.id.startswith("__") and node.id != "__name__":
            raise ValueError(f"{filename}: dunder names are not allowed")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise ValueError(f"{filename}: dunder attributes are not allowed")
        elif isinstance(node, ast.Call):
            name = dotted_name(node.func) or ""
            if name.rsplit(".", 1)[-1] in BLOCKED_CALLS:
                raise ValueError(f"{filename}: blocked call: {name}")
            if name in {"plt.savefig", "figure.savefig"}:
                if not node.args or not isinstance(node.args[0], ast.Constant):
                    raise ValueError(
                        f"{filename}: savefig path must be a literal filename"
                    )
                output_name = node.args[0].value
                if (
                    not isinstance(output_name, str)
                    or Path(output_name).name != output_name
                    or not output_name.lower().endswith(".png")
                ):
                    raise ValueError(
                        f"{filename}: savefig may only write a local PNG filename"
                    )


def limit_child_process() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (TIMEOUT_SECONDS, TIMEOUT_SECONDS + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (20 * 1024 * 1024, 20 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run_code(code: str, work_dir: Path, filename: str) -> str:
    environment = {
        "HOME": str(work_dir),
        "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": str(work_dir / ".matplotlib"),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONHASHSEED": "0",
    }
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=work_dir,
        env=environment,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
        preexec_fn=limit_child_process,
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"{filename}: execution failed:\n{detail}")
    if len(result.stdout) > MAX_OUTPUT_CHARS or len(result.stderr) > MAX_OUTPUT_CHARS:
        raise RuntimeError(f"{filename}: execution output exceeded the size limit")
    if result.stderr.strip():
        print(f"{filename}: {result.stderr.strip()}", file=sys.stderr)
    return result.stdout.strip()


def wrap_line(line: str, width: int = 120) -> list[str]:
    if not line:
        return [""]
    return [line[index : index + width] for index in range(0, len(line), width)]


def write_output_svg(output: str, destination: Path) -> None:
    lines = []
    for line in (output or "Execution completed without printed output.").splitlines():
        lines.extend(wrap_line(line))
    height = max(100, 54 + 24 * len(lines))
    text_lines = "\n".join(
        f'<text x="24" y="{42 + index * 24}">{html.escape(line)}</text>'
        for index, line in enumerate(lines)
    )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="{height}" '
        f'viewBox="0 0 1200 {height}">'
        '<rect width="100%" height="100%" fill="#ffffff"/>'
        '<text x="24" y="26" font-family="sans-serif" font-size="16" '
        'font-weight="bold">Execution output</text>'
        f'<g font-family="monospace" font-size="14" fill="#222222">{text_lines}</g>'
        "</svg>"
    )
    destination.write_text(svg, encoding="utf-8")


def image_link(markdown_path: Path, image_path: Path) -> str:
    relative = Path(os.path.relpath(image_path, markdown_path.parent)).as_posix()
    if not relative.startswith("."):
        relative = f"./{relative}"
    return relative


def result_block(markdown_path: Path, image_paths: list[Path], listing_number: int) -> str:
    lines = ["", "", "<!-- md-listing-results:start -->", ""]
    for image_path in image_paths:
        label = "Графік" if image_path.suffix.lower() == ".png" else "Результат виконання"
        lines.append(
            f"![{label} лістингу {listing_number}]"
            f"({image_link(markdown_path, image_path)})"
        )
        lines.append("")
    lines.extend(["<!-- md-listing-results:end -->", ""])
    return "\n".join(lines)


def update_markdown(text: str, markdown_path: Path, outputs: list[list[Path]]) -> str:
    matches = list(PYTHON_FENCE.finditer(text))
    edits: list[tuple[int, int, str]] = []
    for number, match in enumerate(matches, start=1):
        existing = RESULT_MARKER.match(text, match.end())
        end = existing.end() if existing else match.end()
        replacement = result_block(markdown_path, outputs[number - 1], number)
        edits.append((match.end(), end, replacement))
    for start, end, replacement in reversed(edits):
        text = text[:start] + replacement + text[end:]
    return text


def atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp")
    shutil.copyfile(source, temporary)
    temporary.replace(destination)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Execute allowlisted Python code fences in Markdown files."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate Python listings without executing or changing files",
    )
    args = parser.parse_args()

    markdown_files = sorted(
        path
        for path in ROOT.rglob("*.md")
        if path.is_file()
        and not path.is_symlink()
        and not EXCLUDED_DIRS.intersection(path.relative_to(ROOT).parts[:-1])
    )
    documents = []
    for path in markdown_files:
        text = path.read_text(encoding="utf-8")
        matches = list(PYTHON_FENCE.finditer(text))
        if not matches:
            continue
        for match in matches:
            validate_code(match.group(1), str(path.relative_to(ROOT)))
        documents.append((path, text, matches))

    listing_count = sum(len(matches) for _, _, matches in documents)
    if args.dry_run:
        print(f"Validated {listing_count} Python listings in {len(documents)} Markdown files.")
        return 0
    if not documents:
        print("No runnable Python listings found.")
        return 0

    staged_results: list[tuple[Path, str]] = []
    with tempfile.TemporaryDirectory(prefix="md-listing-runner-") as temporary_root:
        staging = Path(temporary_root)
        for markdown_path, text, matches in documents:
            for number, match in enumerate(matches, start=1):
                work_dir = staging / f"{markdown_path.stem}-{number:02d}"
                work_dir.mkdir()
                relative_name = str(markdown_path.relative_to(ROOT))
                output = run_code(match.group(1), work_dir, relative_name)

                staged_pngs = sorted(work_dir.glob("*.png"))
                for png in staged_pngs:
                    if png.stat().st_size > 20 * 1024 * 1024:
                        raise RuntimeError(f"{relative_name}: generated image is too large")
                output_svg = work_dir / "execution_output.svg"
                write_output_svg(output, output_svg)

            updated = update_markdown(
                text,
                markdown_path,
                [
                    [
                        IMAGE_DIR
                        / f"{markdown_path.stem}_listing_{number:02d}_{png.name}"
                        for png in sorted(
                            (staging / f"{markdown_path.stem}-{number:02d}").glob("*.png")
                        )
                    ]
                    + [
                        IMAGE_DIR
                        / f"{markdown_path.stem}_listing_{number:02d}_output.svg"
                    ]
                    for number in range(1, len(matches) + 1)
                ],
            )
            staged_results.append((markdown_path, updated))

        # All code blocks have succeeded before generated images or Markdown are changed.
        for markdown_path, _ in staged_results:
            matches = list(PYTHON_FENCE.finditer(markdown_path.read_text(encoding="utf-8")))
            for number in range(1, len(matches) + 1):
                work_dir = staging / f"{markdown_path.stem}-{number:02d}"
                pngs = sorted(work_dir.glob("*.png"))
                for png in pngs:
                    atomic_copy(
                        png,
                        IMAGE_DIR / f"{markdown_path.stem}_listing_{number:02d}_{png.name}",
                    )
                atomic_copy(
                    work_dir / "execution_output.svg",
                    IMAGE_DIR / f"{markdown_path.stem}_listing_{number:02d}_output.svg",
                )

        for markdown_path, updated in staged_results:
            temporary = markdown_path.with_name(f".{markdown_path.name}.tmp")
            temporary.write_text(updated, encoding="utf-8")
            temporary.replace(markdown_path)
            print(f"Updated {markdown_path.relative_to(ROOT)}")

    print(f"Added execution images for {listing_count} Python listings.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
