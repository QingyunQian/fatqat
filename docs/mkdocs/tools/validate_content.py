"""Validate the English MkDocs content, root Markdown links, and fragment anchors."""

from __future__ import annotations

import os
import re
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

MKDOCS_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = MKDOCS_ROOT.parent.parent
DOCS_ROOT = MKDOCS_ROOT / "en"

ROOT_MARKDOWN_NAMES = (
    "AGENTS.md",
    "CHANGELOG.md",
    "CODE_OF_CONDUCT.md",
    "CODE_OF_CONDUCT.zh-CN.md",
    "CONTRIBUTING.md",
    "CONTRIBUTING.zh-CN.md",
    "README-KR.md",
    "README.md",
    "README.zh-CN.md",
)

MARKDOWN_DESTINATION = re.compile(
    r"\[!\[[^\]]*\]\((?P<linked_image>[^)\n]+)\)"
    r"(?:\{[^}\n]*\})?\]\((?P<linked_target>[^)\n]+)\)"
    r"|!?\[[^\]]*\]\((?P<destination>[^)\n]+)\)"
)
FRONT_MATTER = re.compile(r"\A---\r?\n(?P<yaml>.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
FENCE_OPEN = re.compile(r"^[ \t]{0,3}(?P<fence>`{3,}|~{3,})(?P<info>[^\r\n]*)$")
ATX_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(?P<heading>.+?)[ \t]*#*[ \t]*$")
ATTR_LIST_ID = re.compile(r"\{[^{}\n]*#(?P<id>[A-Za-z0-9_.:-]+)[^{}\n]*\}")
TRAILING_ATTR_LIST = re.compile(r"[ \t]+\{[^{}\n]*\}\s*$")
HTML_ID = re.compile(r"""\bid\s*=\s*(?:"(?P<dq>[^"]+)"|'(?P<sq>[^']+)')""")
MKDOCSTRINGS_DIRECTIVE = re.compile(r"(?m)^[ \t]*:::[ \t]+\S+")
MARKDOWN_INLINE_LINK = re.compile(r"!?\[([^\]]*)\]\([^)\n]+\)")
HTML_TAG = re.compile(r"<[^>]+>")
HOME_TEMPLATE_DESTINATION = re.compile(
    r'<(?:a|img)\b[^>]*?(?:href|src)="\{\{\s*["\'](?P<destination>[^"\']+)'
    r'["\']\s*\|\s*url\s*\}\}"',
    re.DOTALL,
)
HOME_TEMPLATE_HERO_KEY = re.compile(r"\bhero\.([a-z_][a-z0-9_]*)\b")
GENERATED_ASSET_SUFFIXES = {".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}


def _relative_files(root: Path, *, suffixes: set[str]) -> set[Path]:
    return {
        path.relative_to(root)
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in suffixes
    }


def _strip_fenced_code_blocks(text: str) -> str:
    """Replace fenced code blocks with blank lines so line numbers stay exact."""

    output: list[str] = []
    active_fence: tuple[str, int] | None = None
    for raw_line in text.splitlines(keepends=True):
        ending = (
            "\r\n"
            if raw_line.endswith("\r\n")
            else "\n" if raw_line.endswith("\n") else ""
        )
        line = raw_line[: len(raw_line) - len(ending)]
        if active_fence is None:
            match = FENCE_OPEN.match(line)
            if match:
                fence = match.group("fence")
                info = match.group("info")
                if not (fence[0] == "`" and "`" in info):
                    active_fence = (fence[0], len(fence))
                    output.append(ending)
                    continue
            output.append(raw_line)
            continue
        fence_char, fence_len = active_fence
        stripped_line = line.lstrip(" \t")
        if (
            stripped_line.startswith(fence_char * fence_len)
            and stripped_line.rstrip(" \t").replace(fence_char, "") == ""
        ):
            active_fence = None
        output.append(ending)
    return "".join(output)


def _slugify_heading(heading: str) -> str:
    """Return a Markdown heading slug matching MkDocs/GitHub anchor rules."""

    text = TRAILING_ATTR_LIST.sub("", heading).strip()
    text = MARKDOWN_INLINE_LINK.sub(r"\1", text)
    text = HTML_TAG.sub("", text)
    text = text.replace("`", "")
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[-\s]+", "-", text).strip("-")
    return text


def _collect_markdown_anchors(page: Path) -> tuple[set[str], bool]:
    """Collect explicit HTML/attr IDs and heading slugs from a Markdown page."""

    text = page.read_text(encoding="utf-8")
    body = FRONT_MATTER.sub("", text, count=1)
    stripped = _strip_fenced_code_blocks(body)

    anchors: set[str] = set()
    for match in HTML_ID.finditer(stripped):
        identifier = match.group("dq") or match.group("sq")
        if identifier:
            anchors.add(identifier)
            anchors.add(identifier.lower())
    for match in ATTR_LIST_ID.finditer(stripped):
        identifier = match.group("id")
        anchors.add(identifier)
        anchors.add(identifier.lower())

    slug_counts: Counter[str] = Counter()
    for line in stripped.splitlines():
        heading_match = ATX_HEADING.match(line)
        if not heading_match:
            continue
        slug = _slugify_heading(heading_match.group("heading"))
        if not slug:
            continue
        count = slug_counts[slug]
        slug_counts[slug] += 1
        final_slug = slug if count == 0 else f"{slug}-{count}"
        anchors.add(final_slug)

    has_mkdocstrings = bool(MKDOCSTRINGS_DIRECTIVE.search(stripped))
    return anchors, has_mkdocstrings


def _markdown_destination(raw_destination: str) -> str:
    """Return a Markdown link destination without an optional title."""

    destination = raw_destination.strip()
    if destination.startswith("<") and ">" in destination:
        return destination[1 : destination.index(">")]
    return re.split(r"\s+[\"']", destination, maxsplit=1)[0]


def _resolve_local_target(page: Path, path_text: str) -> Path | None:
    if not path_text:
        return page
    relative = Path(path_text)
    target = Path(os.path.normpath(page.parent / relative))
    candidates = [target]
    if not target.suffix:
        candidates.extend((target.with_suffix(".md"), target / "index.md"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _local_target_exists(
    page: Path,
    destination: str,
    *,
    anchor_cache: dict[Path, tuple[set[str], bool]] | None = None,
) -> bool:
    split = urlsplit(unquote(destination))
    if split.scheme or split.netloc:
        return True
    if split.path and (Path(split.path).is_absolute() or split.path.startswith("/")):
        return True
    if not split.path and not split.fragment:
        return True

    resolved = _resolve_local_target(page, split.path)
    if resolved is None:
        return False

    if not split.fragment or resolved.suffix.lower() != ".md":
        return True

    key = resolved.resolve()
    if anchor_cache is None:
        anchors, has_mkdocstrings = _collect_markdown_anchors(key)
    else:
        if key not in anchor_cache:
            anchor_cache[key] = _collect_markdown_anchors(key)
        anchors, has_mkdocstrings = anchor_cache[key]

    fragment = split.fragment
    if has_mkdocstrings and fragment.startswith("fatqat."):
        return True
    return fragment in anchors or fragment.lower() in anchors


def _markdown_destination_lines(text: str) -> list[tuple[int, str]]:
    """Return 1-based line numbers and destinations outside fenced code."""

    stripped = _strip_fenced_code_blocks(text)
    destinations: list[tuple[int, str]] = []
    for match in MARKDOWN_DESTINATION.finditer(stripped):
        line = stripped.count("\n", 0, match.start()) + 1
        if linked_image := match.group("linked_image"):
            destinations.append((line, _markdown_destination(linked_image)))
            destinations.append(
                (line, _markdown_destination(match.group("linked_target")))
            )
        else:
            destinations.append(
                (line, _markdown_destination(match.group("destination")))
            )
    return destinations


def _front_matter(page: Path) -> dict[str, object]:
    """Return a page's YAML front matter as a mapping."""

    text = page.read_text(encoding="utf-8")
    match = FRONT_MATTER.match(text)
    if not match:
        return {}
    metadata = yaml.safe_load(match.group("yaml")) or {}
    if not isinstance(metadata, dict):
        raise ValueError("front matter must be a mapping")
    return metadata


def validate() -> list[str]:
    errors: list[str] = []
    markdown_paths = _relative_files(DOCS_ROOT, suffixes={".md"})

    home_template = MKDOCS_ROOT / "overrides" / "home.html"
    template_text = home_template.read_text(encoding="utf-8")
    template_hero_keys = set(HOME_TEMPLATE_HERO_KEY.findall(template_text))
    homepage = DOCS_ROOT / "index.md"
    if not homepage.is_file():
        errors.append("en homepage is missing")
    else:
        try:
            metadata = _front_matter(homepage)
        except (ValueError, yaml.YAMLError) as error:
            errors.append(f"Invalid en homepage front matter: {error}")
        else:
            if metadata.get("template") != "home.html":
                errors.append("en homepage must select template: home.html")
            hero = metadata.get("hero")
            if not isinstance(hero, dict):
                errors.append("en homepage hero metadata must be a mapping")
            else:
                empty = sorted(
                    key
                    for key, value in hero.items()
                    if not isinstance(value, str) or not value.strip()
                )
                if empty:
                    errors.append(
                        "en homepage hero values must be non-empty strings: "
                        + ", ".join(empty)
                    )
                if set(hero) != template_hero_keys:
                    missing = template_hero_keys - set(hero)
                    extra = set(hero) - template_hero_keys
                    details = []
                    if missing:
                        details.append("missing " + ", ".join(sorted(missing)))
                    if extra:
                        details.append("unused " + ", ".join(sorted(extra)))
                    errors.append(
                        "en homepage hero metadata does not match home.html: "
                        + "; ".join(details)
                    )

    template_destinations = HOME_TEMPLATE_DESTINATION.findall(template_text)
    if not template_destinations:
        errors.append("Homepage template exposes no local CTA or image destinations")
    anchor_cache: dict[Path, tuple[set[str], bool]] = {}
    if homepage.is_file():
        for destination in template_destinations:
            if not _local_target_exists(
                homepage, destination, anchor_cache=anchor_cache
            ):
                errors.append(
                    f"Broken local template destination for en: {destination}"
                )

    pages_to_check: list[tuple[str, Path]] = [
        (f"en/{relative.as_posix()}", DOCS_ROOT / relative)
        for relative in sorted(markdown_paths)
    ]
    mkdocs_readme = MKDOCS_ROOT / "README.md"
    if mkdocs_readme.is_file():
        pages_to_check.append(("docs/mkdocs/README.md", mkdocs_readme))
    for name in ROOT_MARKDOWN_NAMES:
        root_page = REPO_ROOT / name
        if root_page.is_file():
            pages_to_check.append((name, root_page))

    for label, page in pages_to_check:
        text = page.read_text(encoding="utf-8")
        for line, destination in _markdown_destination_lines(text):
            if not _local_target_exists(page, destination, anchor_cache=anchor_cache):
                errors.append(f"Broken local link in {label}:{line}: {destination}")

    if not errors:
        asset_count = len(
            _relative_files(DOCS_ROOT / "assets", suffixes=GENERATED_ASSET_SUFFIXES)
        )
        download_count = len(
            _relative_files(DOCS_ROOT / "downloads", suffixes={".ipynb", ".py"})
        )
        print(
            f"Validated English documentation content: {len(markdown_paths)} "
            "Markdown pages, "
            f"{asset_count} assets, and {download_count} downloads."
        )
    return errors


def main() -> int:
    errors = validate()
    if errors:
        print("Content validation failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
