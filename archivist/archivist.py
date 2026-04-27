import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import click
import requests

log = logging.getLogger(__name__)

ARXIV_PATTERN = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5}(?:v\d+)?)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")

MAX_PDF_SIZE = 100 * 1024 * 1024  # 100 MB

# Override with $ARCHIVIST_PAPERS_DIR; otherwise defaults to ./papers.
PAPERS_DIR = Path(os.environ.get("ARCHIVIST_PAPERS_DIR") or Path.cwd() / "papers")
LOCKFILE = PAPERS_DIR / "present_papers.lock"


def load_lockfile(path: Path) -> dict[str, str]:
    """Load the lockfile mapping arxiv IDs / URLs to saved file paths."""
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def save_lockfile(path: Path, entries: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sorted_entries = dict(sorted(entries.items()))
    path.write_text(json.dumps(sorted_entries, indent=2) + "\n")


def paper_key(url: str) -> str:
    """Return a canonical key for the lockfile: arxiv ID if possible, else the URL."""
    m = ARXIV_PATTERN.search(url)
    return m.group(1) if m else url


def extract_title(markdown: str) -> str:
    """Extract the first heading from markdown as the paper title.

    Prefers H1, but falls back to the first heading of any level.
    """
    first_heading = None
    for line in markdown.split("\n"):
        m = HEADING_RE.match(line)
        if m:
            if len(m.group(1)) == 1:
                return m.group(2).strip()
            if first_heading is None:
                first_heading = m.group(2).strip()
    if first_heading is not None:
        return first_heading
    raise click.ClickException("Could not extract paper title from converted markdown.")


def slugify(title: str) -> str:
    """Convert a title to a filesystem-friendly slug."""
    slug = title.lower()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_-]+", "_", slug).strip("_")
    return slug


def resolve_pdf_url(url: str) -> str:
    """Convert an arxiv abs URL to a PDF URL, or return the URL as-is."""
    arxiv_match = ARXIV_PATTERN.search(url)
    if arxiv_match:
        return f"https://arxiv.org/pdf/{arxiv_match.group(1)}"
    if not url.endswith(".pdf"):
        click.echo(f"Note: URL does not end in .pdf — assuming it serves a PDF: {url}")
    return url


def fetch_pdf(url: str, dest: Path) -> Path:
    """Download a PDF from a URL to a local file, streaming to disk."""
    with requests.get(
        url,
        headers={"User-Agent": "archivist/0.1"},
        timeout=60,
        stream=True,
    ) as resp:
        resp.raise_for_status()
        downloaded = 0
        with open(dest, "wb") as f:
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                downloaded += len(chunk)
                if downloaded > MAX_PDF_SIZE:
                    raise click.ClickException(
                        f"PDF exceeds {MAX_PDF_SIZE // (1024 * 1024)} MB limit."
                    )
                f.write(chunk)
    return dest


def convert_pdf_to_markdown(pdf_path: Path) -> str:
    """Convert a PDF file to markdown using Docling, skipping images."""
    from docling.document_converter import DocumentConverter

    converter = DocumentConverter()
    result = converter.convert(str(pdf_path))
    return result.document.export_to_markdown(image_placeholder="")


def remove_sections(markdown: str, skip_headings: tuple[str, ...]) -> str:
    """Remove sections whose headings match any of the skip patterns (substring match)."""
    lines = markdown.split("\n")
    result: list[str] = []
    skip_level: int | None = None
    skip_set = {h.lower().strip() for h in skip_headings}

    for line in lines:
        heading_match = HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()

            # A heading at the same or higher level ends the skipped section.
            # The heading itself is then checked against the skip set below,
            # so consecutive skippable sections are handled correctly.
            if skip_level is not None and level <= skip_level:
                skip_level = None

            if skip_level is None and any(s in title.lower() for s in skip_set):
                skip_level = level
                continue

        if skip_level is not None:
            continue

        result.append(line)

    return "\n".join(result)


def is_url(arg: str) -> bool:
    return arg.startswith("http://") or arg.startswith("https://")


def parse_args(args: tuple[str, ...]) -> list[tuple[str, str | None]]:
    """Parse interleaved URL DEST pairs.

    Returns a list of (url, dest_or_none) tuples. Each URL may be followed
    by a destination. If no destination follows a URL, the paper title is
    used automatically.

    Valid forms:
      URL DEST URL DEST   — each paper gets an explicit name
      URL URL             — all papers auto-named (need --folder)
      URL DEST URL        — mixed: first named, second auto-named
    """
    pairs: list[tuple[str, str | None]] = []
    i = 0
    items = list(args)
    while i < len(items):
        if not is_url(items[i]):
            raise click.UsageError(
                f"Expected a URL but got '{items[i]}'. "
                "Arguments must alternate: URL [DEST] URL [DEST] ..."
            )
        url = items[i]
        i += 1
        if i < len(items) and not is_url(items[i]):
            pairs.append((url, items[i]))
            i += 1
        else:
            pairs.append((url, None))

    if not pairs:
        raise click.UsageError("No URLs provided.")

    return pairs


def validate_output_path(out_path: Path, papers_dir: Path) -> None:
    """Ensure the output path is inside the papers directory."""
    try:
        out_path.resolve().relative_to(papers_dir.resolve())
    except ValueError:
        raise click.UsageError(
            f"Output path {out_path} is outside the papers directory {papers_dir}."
        )


@click.command()
@click.argument("args", nargs=-1, required=True)
@click.option(
    "-d",
    "--folder",
    default=None,
    help="Save all papers into this folder under papers/. Used for auto-named papers.",
)
@click.option(
    "--skip-sections",
    "-s",
    multiple=True,
    default=("References", "Bibliography"),
    help="Section headings to remove from output (substring match). Repeatable.",
)
@click.option(
    "--keep-references",
    is_flag=True,
    default=False,
    help="Keep the References/Bibliography sections.",
)
@click.option(
    "--force",
    "-f",
    is_flag=True,
    default=False,
    help="Overwrite existing files and re-download already-present papers.",
)
def main(
    args: tuple[str, ...],
    folder: str | None,
    skip_sections: tuple[str, ...],
    keep_references: bool,
    force: bool,
) -> None:
    """Download and convert PDFs to markdown.

    Arguments alternate between URLs and destinations:
      archivist URL1 ml/turboquant URL2 ml/spinquant
      archivist URL1 ml/turboquant.md
      archivist URL1 URL2 -d ml              # auto-name into folder

    If a URL is not followed by a destination, --folder must be set
    and the paper is auto-named from its title.

    Previously downloaded papers are tracked in present_papers.lock.
    If a paper has already been downloaded, its path is printed and the
    download is skipped. Use --force to re-download.
    """
    pairs = parse_args(args)

    for url, dest in pairs:
        if dest is None and folder is None:
            raise click.UsageError(
                f"No destination for {url}. Either provide a destination "
                "after the URL or use --folder / -d."
            )

    if keep_references:
        skip_sections = tuple(
            s for s in skip_sections if s.lower() not in ("references", "bibliography")
        )

    lock = load_lockfile(LOCKFILE)
    has_prettier = shutil.which("prettier") is not None

    for url, dest in pairs:
        key = paper_key(url)

        if not force and key in lock:
            existing = lock[key]
            existing_abs = PAPERS_DIR / existing
            if existing_abs.exists():
                click.echo(f"Already present: {existing_abs}")
                continue
            del lock[key]

        pdf_url = resolve_pdf_url(url)
        click.echo(f"Fetching PDF from {pdf_url}")

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "paper.pdf"
            fetch_pdf(pdf_url, pdf_path)

            click.echo("Converting PDF to markdown...")
            markdown = convert_pdf_to_markdown(pdf_path)

        if skip_sections:
            markdown = remove_sections(markdown, skip_sections)

        if dest is not None and (dest.endswith("/") or (PAPERS_DIR / dest).is_dir()):
            title_slug = slugify(extract_title(markdown))
            out_path = PAPERS_DIR / dest.rstrip("/") / f"{title_slug}.md"
        elif dest is not None:
            out_name = dest if dest.endswith(".md") else f"{dest}.md"
            out_path = PAPERS_DIR / out_name
        else:
            title_slug = slugify(extract_title(markdown))
            out_path = PAPERS_DIR / folder / f"{title_slug}.md"

        validate_output_path(out_path, PAPERS_DIR)

        if out_path.exists() and not force:
            click.echo(
                f"Warning: {out_path} already exists. Use --force to overwrite.",
                err=True,
            )
            continue

        out_path.parent.mkdir(parents=True, exist_ok=True)
        if not markdown.endswith("\n"):
            markdown += "\n"
        out_path.write_text(markdown)

        if has_prettier:
            proc = subprocess.run(
                ["prettier", "--write", str(out_path)],
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                log.warning("prettier failed on %s: %s", out_path, proc.stderr.strip())

        lock[key] = str(out_path.relative_to(PAPERS_DIR))
        save_lockfile(LOCKFILE, lock)

        click.echo(f"Saved to {out_path}")


@click.command()
@click.argument("papers", nargs=-1, required=True)
def remove(papers: tuple[str, ...]) -> None:
    """Remove papers from disk and the lockfile.

    PAPERS can be file paths relative to papers/ or arXiv IDs:
      archivist-remove ml/turboquant.md
      archivist-remove 2504.19874
    """
    lock = load_lockfile(LOCKFILE)
    changed = False

    for paper in papers:
        if paper in lock:
            rel_path = lock[paper]
            full_path = PAPERS_DIR / rel_path
            if full_path.exists():
                full_path.unlink()
                click.echo(f"Deleted {full_path}")
            del lock[paper]
            changed = True
            continue

        rel = paper if paper.endswith(".md") else f"{paper}.md"
        full_path = PAPERS_DIR / rel

        if not full_path.exists():
            click.echo(f"Not found: {paper}", err=True)
            continue

        full_path.unlink()
        click.echo(f"Deleted {full_path}")

        to_remove = [k for k, v in lock.items() if v == rel]
        for k in to_remove:
            del lock[k]
        changed = True

    if changed:
        save_lockfile(LOCKFILE, lock)


def _resolve_paper(paper: str, lock: dict[str, str]) -> tuple[str, str] | None:
    """Resolve a paper identifier to a (lockfile_key, rel_path) pair.

    Accepts arXiv IDs, lockfile keys, or file paths relative to papers/.
    Returns None if the paper cannot be found.
    """
    if paper in lock:
        return paper, lock[paper]

    rel = paper if paper.endswith(".md") else f"{paper}.md"
    for key, val in lock.items():
        if val == rel:
            return key, val

    return None


@click.command()
@click.argument("paper")
@click.argument("new_name")
def rename(paper: str, new_name: str) -> None:
    """Rename a paper on disk and update the lockfile.

    PAPER can be an arXiv ID, lockfile key, or path relative to papers/:
      archivist-rename 2504.19874 ml/new_name
      archivist-rename ml/old_name ml/new_name
      archivist-rename ml/old_name.md ml/new_name

    NEW_NAME is the new path relative to papers/ (.md appended if missing).
    """
    lock = load_lockfile(LOCKFILE)
    resolved = _resolve_paper(paper, lock)

    if resolved is None:
        raise click.ClickException(f"Paper not found: {paper}")

    key, old_rel = resolved
    old_path = PAPERS_DIR / old_rel

    if not old_path.exists():
        raise click.ClickException(f"File missing from disk: {old_path}")

    new_rel = new_name if new_name.endswith(".md") else f"{new_name}.md"
    new_path = PAPERS_DIR / new_rel
    validate_output_path(new_path, PAPERS_DIR)

    if new_path.exists():
        raise click.ClickException(f"Destination already exists: {new_path}")

    new_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.rename(new_path)

    lock[key] = new_rel
    save_lockfile(LOCKFILE, lock)

    click.echo(f"Renamed {old_rel} -> {new_rel}")
