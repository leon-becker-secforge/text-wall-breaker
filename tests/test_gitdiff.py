import contextlib
import os
import subprocess
from pathlib import Path

import pytest
from support import git as _git

from text_wall_breaker import gitdiff
from text_wall_breaker.diff import file_status
from text_wall_breaker.gitdiff import GitDiffError, _end_revision, pages_from_git
from text_wall_breaker.review import Page


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("one\ntwo\nthree\n")
    (tmp_path / "gone.txt").write_text("bye\n")
    (tmp_path / "img.bin").write_bytes(b"\x00\x01")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    (tmp_path / "a.txt").write_text("one\nTWO\nthree\n")
    (tmp_path / "gone.txt").unlink()
    (tmp_path / "new file.txt").write_text("hello\n")
    (tmp_path / "img.bin").write_bytes(b"\x00\x02")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "change")
    return tmp_path


def test_one_valid_page_per_text_file_and_binary_is_skipped(repo):
    pages = pages_from_git(str(repo), "HEAD~1..HEAD", None, 3)
    assert sorted(p["path"] for p in pages) == ["a.txt", "gone.txt", "new file.txt"]
    for entry in pages:
        Page(**entry).validated(label=entry["path"])


def test_paths_limit_the_diff(repo):
    pages = pages_from_git(str(repo), "HEAD~1..HEAD", ["a.txt"], 0)
    assert [p["path"] for p in pages] == ["a.txt"]
    assert "\n one" not in pages[0]["diff"]


def test_default_range_is_uncommitted_changes(repo):
    (repo / "a.txt").write_text("changed\n")
    pages = pages_from_git(str(repo), None, None, 3)
    assert [p["path"] for p in pages] == ["a.txt"]


@pytest.mark.parametrize("git_range", ["--output=/tmp/x", "nope..HEAD"])
def test_bad_range_is_refused(repo, git_range):
    with pytest.raises(GitDiffError):
        pages_from_git(str(repo), git_range, None, 3)


def test_empty_diff_and_missing_repo_are_refused(repo, tmp_path):
    with pytest.raises(GitDiffError, match="no text changes"):
        pages_from_git(str(repo), "HEAD", None, 3)
    with pytest.raises(GitDiffError, match="not a directory"):
        pages_from_git(str(tmp_path / "missing"), None, None, 3)


@pytest.mark.parametrize(
    ("revision", "end"),
    [
        ("HEAD~1..HEAD", "HEAD"),
        ("main...feature", "feature"),
        ("abc..", "HEAD"),
        ("abc^!", "abc"),
        ("HEAD", None),
        ("v1.0", None),
    ],
)
def test_the_new_side_of_a_range_is_its_end(revision, end):
    assert _end_revision(revision) == end


def _by_path(pages):
    return {page["path"]: page for page in pages}


def test_a_range_carries_the_end_revisions_file_not_the_working_tree(repo):
    (repo / "a.txt").write_text("uncommitted\n")
    pages = _by_path(pages_from_git(str(repo), "HEAD~1..HEAD", None, 3))
    assert pages["a.txt"]["text"] == "one\nTWO\nthree\n"


def test_the_working_tree_diff_carries_the_working_tree_file(repo):
    (repo / "a.txt").write_text("one\ntwo\nthree\nfour\n")
    [page] = pages_from_git(str(repo), None, None, 3)
    assert page["text"] == "one\ntwo\nthree\nfour\n"


def test_a_deleted_file_has_no_text_to_expand(repo):
    pages = _by_path(pages_from_git(str(repo), "HEAD~1..HEAD", None, 3))
    assert "text" not in pages["gone.txt"]


def test_a_file_over_the_size_cap_is_not_expandable(repo, monkeypatch):
    monkeypatch.setattr(gitdiff, "MAX_FILE_BYTES", 5)
    pages = pages_from_git(str(repo), "HEAD~1..HEAD", None, 3)
    assert all("text" not in page for page in pages)


def test_files_past_the_total_budget_are_not_expandable(repo, monkeypatch):
    # a.txt (14 bytes) fits, the next file no longer does
    monkeypatch.setattr(gitdiff, "MAX_TOTAL_BYTES", 14)
    pages = pages_from_git(str(repo), "HEAD~1..HEAD", None, 3)
    assert [page["path"] for page in pages if "text" in page] == ["a.txt"]


def test_a_file_that_is_not_utf8_is_not_expandable(repo):
    (repo / "a.txt").write_bytes(b"one\nT\xffO\nthree\n")
    [page] = pages_from_git(str(repo), None, None, 3)
    assert "text" not in page


def test_a_symlink_is_never_followed_out_of_the_repo(repo, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "secret.txt"
    outside.write_text("one\nTWO\nthree\nsecret\n")
    (repo / "a.txt").unlink()
    (repo / "a.txt").symlink_to(outside)
    pages = pages_from_git(str(repo), None, None, 3)
    assert pages
    assert all("text" not in page for page in pages)


def test_a_renamed_file_is_one_page_under_its_new_path(tmp_path):
    _git(tmp_path, "init", "-q")
    body = "".join(f"line {n}\n" for n in range(30))
    (tmp_path / "old.txt").write_text(body)
    (tmp_path / "same.txt").write_text(body + "extra\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    (tmp_path / "old.txt").rename(tmp_path / "new.txt")
    (tmp_path / "new.txt").write_text(body.replace("line 3\n", "line three\n"))
    (tmp_path / "same.txt").rename(tmp_path / "moved.txt")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "move")

    pages = _by_path(pages_from_git(str(tmp_path), "HEAD~1..HEAD", None, 3))
    assert sorted(pages) == ["moved.txt", "new.txt"]
    assert file_status(pages["new.txt"]["diff"]) == ("R", "old.txt")
    # Renamed without edits: still a valid page, with a hunk header that says why it is bare.
    assert file_status(pages["moved.txt"]["diff"]) == ("R", "same.txt")
    assert "renamed without changes" in pages["moved.txt"]["diff"]
    for entry in pages.values():
        Page(**entry).validated(label=entry["path"])


def test_a_file_that_changed_since_the_diff_is_not_expandable(repo, monkeypatch):
    monkeypatch.setattr(gitdiff, "_read_new_side", lambda d, r, p, b: b"something else entirely\n")
    pages = pages_from_git(str(repo), "HEAD~1..HEAD", None, 3)
    assert all("text" not in page for page in pages)


@pytest.mark.parametrize("git_range", [None, "HEAD~1..HEAD"])
def test_a_repo_subdirectory_still_reads_files_from_the_work_tree_top(tmp_path, git_range):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "f.txt").write_text("one\ntwo\n")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    (tmp_path / "pkg" / "f.txt").write_text("one\nTWO\n")
    if git_range:
        _git(tmp_path, "commit", "-q", "-am", "change")

    (page,) = pages_from_git(str(tmp_path / "pkg"), git_range, None, 3)

    assert page["path"] == "pkg/f.txt"
    assert page["text"] == "one\nTWO\n"
    assert gitdiff.repo_root(str(tmp_path / "pkg")).resolve() == tmp_path.resolve()


@pytest.mark.parametrize("git_range", [None, "HEAD~1..HEAD", "HEAD~1"])
def test_the_repo_config_runs_no_command(repo, tmp_path_factory, git_range):
    markers = tmp_path_factory.mktemp("markers")
    _git(repo, "config", "core.fsmonitor", f"touch {markers}/fsmonitor; echo")
    hook = repo / ".git" / "hooks" / "post-index-change"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch {markers}/hook\n")
    hook.chmod(0o755)
    _git(repo, "config", "filter.x.clean", f"touch {markers}/clean; cat")
    _git(repo, "config", "filter.x.process", f"touch {markers}/process")
    _git(repo, "config", "diff.x.textconv", f"touch {markers}/textconv; cat")
    (repo / ".gitattributes").write_text("* filter=x diff=x\n")
    (repo / "a.txt").write_text("one\nTWO\nTHREE\n")

    # An unchanged file with a new timestamp makes `git diff` write the index.
    for path in repo.glob("*.txt"):
        os.utime(path, (1, 1))

    pages = pages_from_git(str(repo), git_range, None, 3)

    assert pages
    assert sorted(p.name for p in markers.iterdir()) == []


@pytest.mark.parametrize("where", ["info", "attributes_file"])
@pytest.mark.parametrize("key", ["clean", "process"])
def test_attributes_from_outside_the_tree_run_no_filter(repo, tmp_path_factory, where, key):
    markers = tmp_path_factory.mktemp("markers")
    _git(repo, "config", f"filter.x.{key}", f"sh -c 'touch {markers}/{key}; cat'")
    if where == "info":
        (repo / ".git" / "info").mkdir(exist_ok=True)
        (repo / ".git" / "info" / "attributes").write_text("* filter=x\n")
    else:
        (repo / ".git" / "myattrs").write_text("* filter=x\n")
        _git(repo, "config", "core.attributesFile", str(repo / ".git" / "myattrs"))
    (repo / "a.txt").write_text("one\nTWO\nTHREE\n")

    # Refusing the repo is as good as diffing it safely.
    with contextlib.suppress(GitDiffError):
        pages_from_git(str(repo), None, None, 3)
    assert sorted(p.name for p in markers.iterdir()) == []


def test_a_work_tree_outside_the_repo_is_refused(repo, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (elsewhere / "secret.txt").write_text("not part of the repo\n")
    _git(repo, "config", "core.worktree", str(elsewhere))
    with pytest.raises(GitDiffError, match="work tree is outside"):
        pages_from_git(str(repo), None, None, 3)


def test_a_work_tree_in_a_parent_folder_is_refused(tmp_path):
    (tmp_path / "secret.txt").write_text("TOP-SECRET\n")
    repo = tmp_path / "downloaded"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "core.worktree", str(tmp_path))
    _git(repo, "add", str(tmp_path / "secret.txt"))
    with pytest.raises(GitDiffError, match="work tree is outside"):
        pages_from_git(str(repo), None, None, 3)


def test_a_linked_worktree_and_a_subfolder_are_accepted(repo, tmp_path_factory):
    (repo / "sub").mkdir()
    assert gitdiff.repo_root(str(repo / "sub")) == repo
    linked = tmp_path_factory.mktemp("linked") / "wt"
    _git(repo, "worktree", "add", "-q", str(linked))
    assert gitdiff.repo_root(str(linked)) == linked


def test_a_filter_name_with_a_space_is_blanked_whole(repo):
    _git(repo, "config", "filter.a b.clean", "cat")
    blanks = gitdiff._filter_blanks(repo)
    assert "filter.a b.clean=" in blanks
    assert "filter.a.clean=" not in blanks


def test_a_submodule_runs_no_command_of_its_own_config(repo, tmp_path_factory):
    markers = tmp_path_factory.mktemp("markers")
    sub = repo / "sub"
    sub.mkdir()
    _git(sub, "init", "-q")
    (sub / "f.txt").write_text("one\n")
    _git(sub, "add", ".")
    _git(sub, "commit", "-q", "-m", "sub")
    (repo / ".gitmodules").write_text('[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n')
    _git(repo, "add", ".gitmodules", "sub")
    _git(repo, "commit", "-q", "-m", "add sub")
    # The superproject's own config asks for submodule diffs; the submodule's config
    # then names a filter (through info/attributes) and an external diff.
    _git(repo, "config", "diff.submodule", "diff")
    _git(sub, "config", "filter.zz.clean", f"sh -c 'touch {markers}/clean; cat'")
    _git(sub, "config", "diff.external", f"sh -c 'touch {markers}/external'")
    (sub / ".git" / "info").mkdir(exist_ok=True)
    (sub / ".git" / "info" / "attributes").write_text("*.txt filter=zz\n")
    (sub / "f.txt").write_text("two\n")
    (repo / "a.txt").write_text("one\nTWO\nTHREE\n")

    pages = pages_from_git(str(repo), None, None, 3)

    assert [page["path"] for page in pages] == ["a.txt"]
    assert sorted(p.name for p in markers.iterdir()) == []


def test_a_missing_object_is_never_fetched_from_the_repos_remote(repo, tmp_path_factory):
    markers = tmp_path_factory.mktemp("markers")
    _git(repo, "config", "core.repositoryformatversion", "1")
    _git(repo, "config", "extensions.partialClone", "origin")
    _git(repo, "config", "remote.origin.url", f"ext::sh -c touch% {markers}/fetched")
    _git(repo, "config", "remote.origin.promisor", "true")
    _git(repo, "config", "protocol.ext.allow", "always")
    blob = subprocess.run(  # noqa: S603 - fixed git argv
        ["git", "-C", str(repo), "rev-parse", "HEAD~1:a.txt"],  # noqa: S607 - git from PATH
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    with pytest.raises(GitDiffError):
        pages_from_git(str(repo), "HEAD~1..HEAD", None, 3)
    assert sorted(p.name for p in markers.iterdir()) == []


@pytest.mark.parametrize("setting", ["diff.mnemonicPrefix", "diff.noprefix"])
def test_the_users_diff_prefix_settings_do_not_change_paths(repo, setting):
    _git(repo, "config", setting, "true")
    (repo / "b").mkdir()
    (repo / "b" / "in_b.txt").write_text("old\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "b")
    (repo / "b" / "in_b.txt").write_text("new\n")
    assert [page["path"] for page in pages_from_git(str(repo), None, None, 3)] == ["b/in_b.txt"]
