

"""Tests for the archivist CLI tool."""

import json
import subprocess
from unittest.mock import patch

import click
import pytest
from click.testing import CliRunner

from archivist.archivist import (
    ARXIV_PATTERN,
    extract_title,
    load_lockfile,
    main,
    paper_key,
    parse_args,
    remove,
    remove_sections,
    rename,
    resolve_pdf_url,
    save_lockfile,
    slugify,
)

# ARXIV_PATTERN


class TestArxivPattern:
    @pytest.mark.parametrize(
        "url, expected_id",
        [
            ("https://arxiv.org/abs/2504.19874", "2504.19874"),
            ("https://arxiv.org/pdf/2504.19874", "2504.19874"),
            ("https://arxiv.org/abs/2504.19874v2", "2504.19874v2"),
            ("https://arxiv.org/pdf/2301.01234v1", "2301.01234v1"),
            ("https://arxiv.org/abs/2301.1234", "2301.1234"),
        ],
    )
    def test_matches_valid_urls(self, url, expected_id):
        m = ARXIV_PATTERN.search(url)
        assert m is not None
        assert m.group(1) == expected_id

    @pytest.mark.parametrize(
        "url",
        [
            "https://example.com/paper.pdf",
            "https://arxiv.org/list/cs.AI/2024",
            "https://arxiv.org/abs/",
        ],
    )
    def test_no_match_for_non_arxiv(self, url):
        assert ARXIV_PATTERN.search(url) is None


# slugify


class TestSlugify:
    def test_basic(self):
        assert slugify("Hello World") == "hello_world"

    def test_special_characters(self):
        assert slugify("TurboQuant: 8-bit Fun!") == "turboquant_8_bit_fun"

    def test_extra_whitespace(self):
        assert slugify("  lots   of   spaces  ") == "lots_of_spaces"

    def test_hyphens_become_underscores(self):
        assert slugify("mixed-case Title") == "mixed_case_title"

    def test_empty_after_strip(self):
        assert slugify("!!!") == ""


# extract_title


class TestExtractTitle:
    def test_extracts_h1(self):
        md = "# My Great Paper\n\nSome body text.\n## Section 2"
        assert extract_title(md) == "My Great Paper"

    def test_ignores_h2(self):
        md = "## Not a title\n\n# Actual Title"
        assert extract_title(md) == "Actual Title"

    def test_falls_back_to_h2(self):
        md = "## Only subsections\n\nNo top-level heading here."
        assert extract_title(md) == "Only subsections"

    def test_raises_when_no_headings(self):
        md = "No headings at all in this document."
        with pytest.raises(click.ClickException):
            extract_title(md)


# remove_sections


class TestRemoveSections:
    SAMPLE = "\n".join(
        [
            "# Title",
            "",
            "Intro text.",
            "",
            "## Methods",
            "",
            "Methods text.",
            "",
            "## References",
            "",
            "Ref 1.",
            "Ref 2.",
            "",
            "## Appendix",
            "",
            "Appendix text.",
        ]
    )

    def test_removes_references(self):
        result = remove_sections(self.SAMPLE, ("References",))
        assert "Ref 1." not in result
        assert "Ref 2." not in result
        assert "## References" not in result

    def test_keeps_surrounding_sections(self):
        result = remove_sections(self.SAMPLE, ("References",))
        assert "Methods text." in result
        assert "Appendix text." in result

    def test_removes_multiple_sections(self):
        result = remove_sections(self.SAMPLE, ("References", "Appendix"))
        assert "Ref 1." not in result
        assert "Appendix text." not in result
        assert "Methods text." in result

    def test_no_sections_removed(self):
        result = remove_sections(self.SAMPLE, ())
        assert result == self.SAMPLE

    def test_substring_match(self):
        result = remove_sections(self.SAMPLE, ("reference",))
        assert "Ref 1." not in result

    def test_nested_headings_removed(self):
        md = "\n".join(
            [
                "# Title",
                "## References",
                "### Sub-ref",
                "Some ref.",
                "## Next Section",
                "Kept.",
            ]
        )
        result = remove_sections(md, ("References",))
        assert "Sub-ref" not in result
        assert "Some ref." not in result
        assert "Kept." in result


# parse_args


class TestParseArgs:
    def test_single_url_with_dest(self):
        pairs = parse_args(("https://arxiv.org/abs/2504.19874", "ml/turbo"))
        assert pairs == [("https://arxiv.org/abs/2504.19874", "ml/turbo")]

    def test_single_url_with_md_dest(self):
        pairs = parse_args(("https://arxiv.org/abs/2504.19874", "ml/paper.md"))
        assert pairs == [("https://arxiv.org/abs/2504.19874", "ml/paper.md")]

    def test_single_url_no_dest(self):
        pairs = parse_args(("https://arxiv.org/abs/2504.19874",))
        assert pairs == [("https://arxiv.org/abs/2504.19874", None)]

    def test_multiple_url_dest_pairs(self):
        pairs = parse_args(
            (
                "https://arxiv.org/abs/2504.19874",
                "ml/turboquant",
                "https://arxiv.org/abs/2405.16406",
                "ml/spinquant",
            )
        )
        assert len(pairs) == 2
        assert pairs[0] == ("https://arxiv.org/abs/2504.19874", "ml/turboquant")
        assert pairs[1] == ("https://arxiv.org/abs/2405.16406", "ml/spinquant")

    def test_multiple_urls_no_dests(self):
        pairs = parse_args(
            (
                "https://arxiv.org/abs/2504.19874",
                "https://arxiv.org/abs/2405.16406",
            )
        )
        assert pairs == [
            ("https://arxiv.org/abs/2504.19874", None),
            ("https://arxiv.org/abs/2405.16406", None),
        ]

    def test_mixed_with_and_without_dest(self):
        pairs = parse_args(
            (
                "https://arxiv.org/abs/2504.19874",
                "ml/turboquant",
                "https://arxiv.org/abs/2405.16406",
            )
        )
        assert pairs == [
            ("https://arxiv.org/abs/2504.19874", "ml/turboquant"),
            ("https://arxiv.org/abs/2405.16406", None),
        ]

    def test_rejects_dest_before_url(self):
        with pytest.raises(click.UsageError, match="Expected a URL"):
            parse_args(("ml", "https://arxiv.org/abs/2504.19874"))

    def test_rejects_empty(self):
        with pytest.raises(click.UsageError, match="No URLs"):
            parse_args(())


# paper_key


class TestPaperKey:
    def test_arxiv_url_returns_id(self):
        assert paper_key("https://arxiv.org/abs/2504.19874") == "2504.19874"

    def test_arxiv_pdf_returns_id(self):
        assert paper_key("https://arxiv.org/pdf/2504.19874v2") == "2504.19874v2"

    def test_non_arxiv_returns_url(self):
        url = "https://example.com/paper.pdf"
        assert paper_key(url) == url


# lockfile


class TestLockfile:
    def test_load_missing_file(self, tmp_path):
        assert load_lockfile(tmp_path / "nonexistent.lock") == {}

    def test_round_trip(self, tmp_path):
        path = tmp_path / "test.lock"
        data = {"2504.19874": "ml/turboquant.md", "2405.16406": "ml/spinquant.md"}
        save_lockfile(path, data)
        assert load_lockfile(path) == data

    def test_lockfile_is_json(self, tmp_path):
        path = tmp_path / "test.lock"
        save_lockfile(path, {"2504.19874": "ml/paper.md"})
        parsed = json.loads(path.read_text())
        assert parsed == {"2504.19874": "ml/paper.md"}


# CLI integration (main)


FAKE_MARKDOWN = "\n".join(
    [
        "# A Fake Paper Title",
        "",
        "## Introduction",
        "Hello world.",
        "",
        "## References",
        "Ref 1.",
    ]
)


def _mock_run(runner, args, tmp_path):
    """Run the CLI with mocked fetch_pdf and convert_pdf_to_markdown."""
    lockfile = tmp_path / "present_papers.lock"
    with (
        patch("archivist.archivist.fetch_pdf") as mock_fetch,
        patch(
            "archivist.archivist.convert_pdf_to_markdown",
            return_value=FAKE_MARKDOWN,
        ),
        patch("archivist.archivist.PAPERS_DIR", tmp_path),
        patch("archivist.archivist.LOCKFILE", lockfile),
    ):
        mock_fetch.side_effect = lambda url, dest: dest.write_bytes(b"%PDF-fake")
        return runner.invoke(main, args), lockfile


class TestCLI:
    def test_arxiv_abs_url_converted_to_pdf(self, tmp_path):
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        with (
            patch("archivist.archivist.fetch_pdf") as mock_fetch,
            patch(
                "archivist.archivist.convert_pdf_to_markdown",
                return_value=FAKE_MARKDOWN,
            ),
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
        ):
            mock_fetch.side_effect = lambda url, dest: dest.write_bytes(b"%PDF-fake")
            result = runner.invoke(main, ["https://arxiv.org/abs/2504.19874", "out.md"])
            assert result.exit_code == 0
            fetched_url = mock_fetch.call_args[0][0]
            assert "/pdf/2504.19874" in fetched_url

    def test_non_pdf_non_arxiv_url_accepted_with_note(self, tmp_path):
        runner = CliRunner()
        result, _ = _mock_run(runner, ["https://example.com/page", "out.md"], tmp_path)
        assert result.exit_code == 0
        assert "does not end in .pdf" in result.output

    def test_explicit_dest(self, tmp_path):
        runner = CliRunner()
        result, _ = _mock_run(
            runner, ["https://arxiv.org/abs/2504.19874", "ml/custom.md"], tmp_path
        )
        assert result.exit_code == 0
        assert (tmp_path / "ml" / "custom.md").exists()

    def test_auto_name_with_folder(self, tmp_path):
        runner = CliRunner()
        result, _ = _mock_run(
            runner,
            ["https://arxiv.org/abs/2504.19874", "-d", "ml"],
            tmp_path,
        )
        assert result.exit_code == 0
        assert (tmp_path / "ml" / "a_fake_paper_title.md").exists()

    def test_auto_name_without_folder_fails(self, tmp_path):
        runner = CliRunner()
        result, _ = _mock_run(runner, ["https://arxiv.org/abs/2504.19874"], tmp_path)
        assert result.exit_code != 0

    def test_refuses_overwrite_without_force(self, tmp_path):
        runner = CliRunner()
        (tmp_path / "exists.md").write_text("old")
        result, _ = _mock_run(
            runner, ["https://arxiv.org/abs/2504.19874", "exists.md"], tmp_path
        )
        assert "already exists" in result.output + (result.stderr or "")

    def test_force_overwrites(self, tmp_path):
        runner = CliRunner()
        (tmp_path / "exists.md").write_text("old")
        result, _ = _mock_run(
            runner,
            ["https://arxiv.org/abs/2504.19874", "exists.md", "--force"],
            tmp_path,
        )
        assert result.exit_code == 0
        assert (tmp_path / "exists.md").read_text() != "old"

    def test_keep_references(self, tmp_path):
        runner = CliRunner()
        result, _ = _mock_run(
            runner,
            ["https://arxiv.org/abs/2504.19874", "out.md", "--keep-references"],
            tmp_path,
        )
        assert result.exit_code == 0
        content = (tmp_path / "out.md").read_text()
        assert "Ref 1." in content

    def test_default_strips_references(self, tmp_path):
        runner = CliRunner()
        result, _ = _mock_run(
            runner, ["https://arxiv.org/abs/2504.19874", "out.md"], tmp_path
        )
        assert result.exit_code == 0
        content = (tmp_path / "out.md").read_text()
        assert "Ref 1." not in content

    def test_direct_pdf_url_accepted(self, tmp_path):
        runner = CliRunner()
        result, _ = _mock_run(
            runner, ["https://example.com/paper.pdf", "out.md"], tmp_path
        )
        assert result.exit_code == 0

    # Multi-paper tests

    def test_interleaved_url_dest_pairs(self, tmp_path):
        runner = CliRunner()
        result, lockfile = _mock_run(
            runner,
            [
                "https://arxiv.org/abs/2504.19874",
                "ml/turboquant",
                "https://arxiv.org/abs/2405.16406",
                "ml/spinquant",
            ],
            tmp_path,
        )
        assert result.exit_code == 0
        assert (tmp_path / "ml" / "turboquant.md").exists()
        assert (tmp_path / "ml" / "spinquant.md").exists()
        lock = json.loads(lockfile.read_text())
        assert "2504.19874" in lock
        assert "2405.16406" in lock

    def test_multiple_auto_named_with_folder(self, tmp_path):
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        titles = iter(
            [
                "# First Paper Title\n\nBody one.",
                "# Second Paper Title\n\nBody two.",
            ]
        )
        with (
            patch("archivist.archivist.fetch_pdf") as mock_fetch,
            patch(
                "archivist.archivist.convert_pdf_to_markdown",
                side_effect=lambda _: next(titles),
            ),
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
        ):
            mock_fetch.side_effect = lambda url, dest: dest.write_bytes(b"%PDF-fake")
            result = runner.invoke(
                main,
                [
                    "https://arxiv.org/abs/2504.19874",
                    "https://arxiv.org/abs/2405.16406",
                    "-d",
                    "ml",
                ],
            )
        assert result.exit_code == 0
        assert (tmp_path / "ml" / "first_paper_title.md").exists()
        assert (tmp_path / "ml" / "second_paper_title.md").exists()
        lock = json.loads(lockfile.read_text())
        assert "2504.19874" in lock
        assert "2405.16406" in lock

    def test_rejects_path_outside_papers_dir(self, tmp_path):
        runner = CliRunner()
        result, _ = _mock_run(
            runner,
            ["https://arxiv.org/abs/2504.19874", "../../etc/evil"],
            tmp_path,
        )
        assert result.exit_code != 0

    # Lockfile integration tests

    def test_lockfile_written_on_save(self, tmp_path):
        runner = CliRunner()
        _, lockfile = _mock_run(
            runner,
            ["https://arxiv.org/abs/2504.19874", "-d", "ml"],
            tmp_path,
        )
        assert lockfile.exists()
        lock = json.loads(lockfile.read_text())
        assert "2504.19874" in lock
        assert lock["2504.19874"] == "ml/a_fake_paper_title.md"

    def test_skips_already_present_paper(self, tmp_path):
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        (tmp_path / "ml").mkdir()
        (tmp_path / "ml" / "existing.md").write_text("old content")
        save_lockfile(lockfile, {"2504.19874": "ml/existing.md"})

        with (
            patch("archivist.archivist.fetch_pdf") as mock_fetch,
            patch(
                "archivist.archivist.convert_pdf_to_markdown",
                return_value=FAKE_MARKDOWN,
            ),
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
        ):
            mock_fetch.side_effect = lambda url, dest: dest.write_bytes(b"%PDF-fake")
            result = runner.invoke(
                main, ["https://arxiv.org/abs/2504.19874", "ml/existing"]
            )
            assert result.exit_code == 0
            assert "Already present" in result.output
            mock_fetch.assert_not_called()

    def test_redownloads_if_file_deleted(self, tmp_path):
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        save_lockfile(lockfile, {"2504.19874": "ml/gone.md"})

        result, _ = _mock_run(
            runner,
            ["https://arxiv.org/abs/2504.19874", "-d", "ml"],
            tmp_path,
        )
        assert result.exit_code == 0
        assert "Saved to" in result.output

    def test_force_redownloads_present_paper(self, tmp_path):
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        (tmp_path / "ml").mkdir()
        (tmp_path / "ml" / "existing.md").write_text("old content")
        save_lockfile(lockfile, {"2504.19874": "ml/existing.md"})

        with (
            patch("archivist.archivist.fetch_pdf") as mock_fetch,
            patch(
                "archivist.archivist.convert_pdf_to_markdown",
                return_value=FAKE_MARKDOWN,
            ),
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
        ):
            mock_fetch.side_effect = lambda url, dest: dest.write_bytes(b"%PDF-fake")
            result = runner.invoke(
                main,
                ["https://arxiv.org/abs/2504.19874", "-d", "ml", "--force"],
            )
            assert result.exit_code == 0
            assert "Saved to" in result.output
            mock_fetch.assert_called_once()

    def test_mixed_skip_and_download(self, tmp_path):
        """One paper in lock, the other new — skip first, download second."""
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        (tmp_path / "ml").mkdir()
        (tmp_path / "ml" / "existing.md").write_text("old content")
        save_lockfile(lockfile, {"2504.19874": "ml/existing.md"})

        with (
            patch("archivist.archivist.fetch_pdf") as mock_fetch,
            patch(
                "archivist.archivist.convert_pdf_to_markdown",
                return_value=FAKE_MARKDOWN,
            ),
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
        ):
            mock_fetch.side_effect = lambda url, dest: dest.write_bytes(b"%PDF-fake")
            result = runner.invoke(
                main,
                [
                    "https://arxiv.org/abs/2504.19874",
                    "ml/existing",
                    "https://arxiv.org/abs/2405.16406",
                    "ml/new_paper",
                ],
            )
            assert result.exit_code == 0
            assert "Already present" in result.output
            assert "Saved to" in result.output
            mock_fetch.assert_called_once()
            assert (tmp_path / "ml" / "new_paper.md").exists()
            assert (tmp_path / "ml" / "existing.md").read_text() == "old content"
            lock = json.loads(lockfile.read_text())
            assert "2504.19874" in lock
            assert "2405.16406" in lock


# Remove command


class TestRemove:
    def _setup(self, tmp_path):
        lockfile = tmp_path / "present_papers.lock"
        (tmp_path / "ml").mkdir()
        (tmp_path / "ml" / "turboquant.md").write_text("paper content")
        (tmp_path / "ml" / "spinquant.md").write_text("paper content")
        save_lockfile(
            lockfile,
            {
                "2504.19874": "ml/turboquant.md",
                "2405.16406": "ml/spinquant.md",
            },
        )
        return lockfile

    def _run_remove(self, runner, args, tmp_path, lockfile):
        with (
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
        ):
            return runner.invoke(remove, args)

    def test_remove_by_arxiv_id(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_remove(runner, ["2504.19874"], tmp_path, lockfile)
        assert result.exit_code == 0
        assert "Deleted" in result.output
        assert not (tmp_path / "ml" / "turboquant.md").exists()
        lock = json.loads(lockfile.read_text())
        assert "2504.19874" not in lock
        assert "2405.16406" in lock

    def test_remove_by_path(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_remove(runner, ["ml/turboquant.md"], tmp_path, lockfile)
        assert result.exit_code == 0
        assert "Deleted" in result.output
        assert not (tmp_path / "ml" / "turboquant.md").exists()
        lock = json.loads(lockfile.read_text())
        assert "2504.19874" not in lock

    def test_remove_by_path_without_md(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_remove(runner, ["ml/turboquant"], tmp_path, lockfile)
        assert result.exit_code == 0
        assert not (tmp_path / "ml" / "turboquant.md").exists()

    def test_remove_multiple(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_remove(
            runner, ["2504.19874", "2405.16406"], tmp_path, lockfile
        )
        assert result.exit_code == 0
        assert not (tmp_path / "ml" / "turboquant.md").exists()
        assert not (tmp_path / "ml" / "spinquant.md").exists()
        lock = json.loads(lockfile.read_text())
        assert len(lock) == 0

    def test_remove_not_found(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_remove(runner, ["nonexistent"], tmp_path, lockfile)
        assert "Not found" in result.output


# resolve_pdf_url


class TestResolvePdfUrl:
    def test_arxiv_abs_to_pdf(self):
        assert (
            resolve_pdf_url("https://arxiv.org/abs/2504.19874")
            == "https://arxiv.org/pdf/2504.19874"
        )

    def test_arxiv_pdf_unchanged(self):
        assert (
            resolve_pdf_url("https://arxiv.org/pdf/2504.19874")
            == "https://arxiv.org/pdf/2504.19874"
        )

    def test_direct_pdf_url_returned(self):
        url = "https://example.com/paper.pdf"
        assert resolve_pdf_url(url) == url

    def test_non_pdf_url_accepted(self):
        url = "https://openreview.net/forum?id=abc123"
        assert resolve_pdf_url(url) == url


# Non-arXiv lockfile dedup


class TestNonArxivLockfileDedup:
    def test_skips_already_present_non_arxiv_paper(self, tmp_path):
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        url = "https://example.com/paper.pdf"
        (tmp_path / "existing.md").write_text("old content")
        save_lockfile(lockfile, {url: "existing.md"})

        with (
            patch("archivist.archivist.fetch_pdf") as mock_fetch,
            patch(
                "archivist.archivist.convert_pdf_to_markdown",
                return_value=FAKE_MARKDOWN,
            ),
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
        ):
            mock_fetch.side_effect = lambda u, dest: dest.write_bytes(b"%PDF-fake")
            result = runner.invoke(main, [url, "existing"])
            assert result.exit_code == 0
            assert "Already present" in result.output
            mock_fetch.assert_not_called()


# Prettier integration


class TestPrettierIntegration:
    def test_prettier_called_when_available(self, tmp_path):
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        with (
            patch("archivist.archivist.fetch_pdf") as mock_fetch,
            patch(
                "archivist.archivist.convert_pdf_to_markdown",
                return_value=FAKE_MARKDOWN,
            ),
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
            patch(
                "archivist.archivist.shutil.which",
                return_value="/usr/bin/prettier",
            ),
            patch("archivist.archivist.subprocess.run") as mock_run,
        ):
            mock_fetch.side_effect = lambda url, dest: dest.write_bytes(b"%PDF-fake")
            mock_run.return_value = subprocess.CompletedProcess([], 0, "", "")
            result = runner.invoke(main, ["https://arxiv.org/abs/2504.19874", "out.md"])
            assert result.exit_code == 0
            mock_run.assert_called_once()
            call_args = mock_run.call_args[0][0]
            assert call_args[0] == "prettier"
            assert call_args[1] == "--write"

    def test_prettier_not_called_when_absent(self, tmp_path):
        runner = CliRunner()
        lockfile = tmp_path / "present_papers.lock"
        with (
            patch("archivist.archivist.fetch_pdf") as mock_fetch,
            patch(
                "archivist.archivist.convert_pdf_to_markdown",
                return_value=FAKE_MARKDOWN,
            ),
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
            patch("archivist.archivist.shutil.which", return_value=None),
            patch("archivist.archivist.subprocess.run") as mock_run,
        ):
            mock_fetch.side_effect = lambda url, dest: dest.write_bytes(b"%PDF-fake")
            result = runner.invoke(main, ["https://arxiv.org/abs/2504.19874", "out.md"])
            assert result.exit_code == 0
            mock_run.assert_not_called()


# Rename command


class TestRename:
    def _setup(self, tmp_path):
        lockfile = tmp_path / "present_papers.lock"
        (tmp_path / "ml").mkdir()
        (tmp_path / "ml" / "turboquant.md").write_text("paper content")
        save_lockfile(lockfile, {"2504.19874": "ml/turboquant.md"})
        return lockfile

    def _run_rename(self, runner, args, tmp_path, lockfile):
        with (
            patch("archivist.archivist.PAPERS_DIR", tmp_path),
            patch("archivist.archivist.LOCKFILE", lockfile),
        ):
            return runner.invoke(rename, args)

    def test_rename_by_arxiv_id(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_rename(
            runner, ["2504.19874", "ml/new_name"], tmp_path, lockfile
        )
        assert result.exit_code == 0
        assert not (tmp_path / "ml" / "turboquant.md").exists()
        assert (tmp_path / "ml" / "new_name.md").exists()
        assert (tmp_path / "ml" / "new_name.md").read_text() == "paper content"
        lock = json.loads(lockfile.read_text())
        assert lock["2504.19874"] == "ml/new_name.md"

    def test_rename_by_path(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_rename(
            runner, ["ml/turboquant", "ml/renamed"], tmp_path, lockfile
        )
        assert result.exit_code == 0
        assert not (tmp_path / "ml" / "turboquant.md").exists()
        assert (tmp_path / "ml" / "renamed.md").exists()
        lock = json.loads(lockfile.read_text())
        assert lock["2504.19874"] == "ml/renamed.md"

    def test_rename_by_path_with_md(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_rename(
            runner, ["ml/turboquant.md", "ml/renamed.md"], tmp_path, lockfile
        )
        assert result.exit_code == 0
        assert (tmp_path / "ml" / "renamed.md").exists()

    def test_rename_to_new_folder(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_rename(
            runner, ["2504.19874", "quantization/turboquant"], tmp_path, lockfile
        )
        assert result.exit_code == 0
        assert (tmp_path / "quantization" / "turboquant.md").exists()
        assert not (tmp_path / "ml" / "turboquant.md").exists()

    def test_rename_not_found(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_rename(runner, ["nonexistent", "ml/new"], tmp_path, lockfile)
        assert result.exit_code != 0
        assert "not found" in result.output.lower()

    def test_rename_dest_exists(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        (tmp_path / "ml" / "taken.md").write_text("other")
        result = self._run_rename(
            runner, ["2504.19874", "ml/taken"], tmp_path, lockfile
        )
        assert result.exit_code != 0
        assert "already exists" in result.output.lower()
        # Original file should be untouched
        assert (tmp_path / "ml" / "turboquant.md").exists()

    def test_rename_rejects_path_outside_papers_dir(self, tmp_path):
        runner = CliRunner()
        lockfile = self._setup(tmp_path)
        result = self._run_rename(
            runner, ["2504.19874", "../../etc/evil"], tmp_path, lockfile
        )
        assert result.exit_code != 0
