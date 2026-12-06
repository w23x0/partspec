"""PDF page inventory helpers and safe output directories; no rendering."""

import pytest

from kicad_partspec.artifacts import artifact_directory, content_hash, parse_json, workspace_path
from kicad_partspec.documents import index_pages, parse_pages, preview_candidates


def test_textless_and_broken_pages_survive_inventory_and_preview_selection():
    texts = ["ordinary searchable body " * 10 for _ in range(40)]
    texts[7], texts[10], texts[20] = "", "�\x01", "TYPICAL APPLICATION " * 8
    pages = index_pages(texts, ["not present"])
    assert [page["page"] for page in pages] == list(range(1, 41))
    assert pages[7]["text_quality"] == "sparse"
    assert pages[10]["text_quality"] == "broken"
    assert pages[20]["topics"] == ["application"]
    assert {8, 11, 21} <= set(preview_candidates(pages, 24))
    assert all(page["preview"] is None for page in pages)


def test_page_batches_are_bounded_and_use_pdf_indexes():
    assert parse_pages(" 1, 7-9, 8", maximum=10) == [1, 7, 8, 9]
    for expression in ("0", "9-7", "1-33", "11", "", "1,,2"):
        with pytest.raises(ValueError):
            parse_pages(expression, maximum=10)


def test_failed_artifacts_are_not_published_and_existing_work_is_preserved(tmp_path):
    destination = tmp_path / "packet"
    with pytest.raises(ValueError), artifact_directory(destination) as staging:
        (staging / "partial.txt").write_text("incomplete")
        raise ValueError("render failed")
    assert not destination.exists()
    with artifact_directory(destination) as staging:
        (staging / "original.txt").write_text("keep")
    with pytest.raises(FileExistsError), artifact_directory(destination):
        pytest.fail("must not overwrite an existing packet")
    assert (destination / "original.txt").read_text() == "keep"
    (tmp_path / "escape").symlink_to(tmp_path.parent, target_is_directory=True)
    with pytest.raises(ValueError):
        workspace_path(tmp_path, "escape/outside.json")


def test_strict_json_and_canonical_hash():
    with pytest.raises(ValueError):
        parse_json('{"a": 1, "a": 2}')
    with pytest.raises(ValueError):
        parse_json('{"a": NaN}')
    assert content_hash({"b": 1, "a": [1, 2]}) == content_hash({"a": [1, 2], "b": 1})
