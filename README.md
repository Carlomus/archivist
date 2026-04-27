# Archivist

Downloads academic papers (PDFs) and converts them to markdown using
[Docling](https://github.com/DS4SD/docling). Papers are saved under
`papers/` and tracked in `present_papers.lock` to avoid re-downloading.

## Install

```bash
# from the repo root, in a virtualenv
pip install -e .
```

This exposes three CLI commands: `archivist`, `archivist-rename`, `archivist-remove`.

## Usage

```bash
# Single paper, explicit name
archivist https://arxiv.org/abs/2504.19874 ml/turboquant

# Single paper, full path with .md
archivist https://arxiv.org/abs/2504.19874 ml/turboquant.md

# Multiple papers, each with a destination
archivist \
  https://arxiv.org/abs/2504.19874 ml/turboquant \
  https://arxiv.org/abs/2405.16406 ml/spinquant

# Auto-name from paper titles into a folder
archivist \
  https://arxiv.org/abs/2504.19874 \
  https://arxiv.org/abs/2405.16406 \
  -d ml
```

Arguments alternate between URLs and destinations: `URL DEST URL DEST`.
If a URL has no destination, use `-d FOLDER` to auto-name from the paper title.
ArXiv `/abs/` URLs are automatically converted to `/pdf/` URLs.
All papers must be saved inside `papers/` or its subdirectories.

By default papers are written to `./papers/` relative to the current
working directory. Set `ARCHIVIST_PAPERS_DIR` to override.

## Options

| Flag                         | Description                                                                                      |
| ---------------------------- | ------------------------------------------------------------------------------------------------ |
| `-d`, `--folder`             | Save auto-named papers into this folder under papers/                                            |
| `-f`, `--force`              | Re-download and overwrite existing papers                                                        |
| `-s`, `--skip-sections TEXT` | Section headings to strip (substring match, repeatable). Defaults to References and Bibliography |
| `--keep-references`          | Keep References/Bibliography sections                                                            |

## Renaming papers

```bash
archivist-rename 2504.19874 ml/new_name
archivist-rename ml/turboquant ml/new_name
archivist-rename 2504.19874 quantization/turboquant
```

This renames the markdown file on disk and updates the lockfile entry.
Parent directories are created automatically.

## Removing papers

```bash
archivist-remove 2504.19874
archivist-remove ml/turboquant
archivist-remove 2504.19874 ml/spinquant
```

## Lockfile

`papers/present_papers.lock` is a JSON file mapping arXiv IDs (or raw URLs
for non-arXiv papers) to their saved file paths. Before downloading,
archivist checks this file and skips papers already present.

## Tests

```bash
pip install -e ".[dev]"
pytest
```
