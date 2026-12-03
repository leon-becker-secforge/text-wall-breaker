from pathlib import Path

import pytest
from support import git as _git

from text_wall_breaker import page
from text_wall_breaker.ask import AskRequest, InvalidAsk, Option
from text_wall_breaker.gitdiff import describe_checkout
from text_wall_breaker.origin import AGENT_MAX_CHARS, render_origin, validated_agent
from text_wall_breaker.review import InvalidReview, ReviewRequest
from text_wall_breaker.review import Page as ReviewPage
from text_wall_breaker.show import InvalidShow, ShowRequest


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("x\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    return root


def test_agent_is_trimmed_and_empty_means_none():
    assert validated_agent("  Reviewer  ") == "Reviewer"
    assert validated_agent("   ") is None
    assert validated_agent(None) is None


@pytest.mark.parametrize("agent", ["two\nlines", "x" * (AGENT_MAX_CHARS + 1)])
def test_agent_must_be_one_short_line(agent):
    with pytest.raises(ValueError, match="agent"):
        validated_agent(agent)


def test_agent_of_exactly_the_limit_is_accepted():
    assert validated_agent("x" * AGENT_MAX_CHARS) == "x" * AGENT_MAX_CHARS


def test_checkout_in_a_repository_names_project_and_branch(repo):
    assert describe_checkout(repo) == ("proj", "main", None)
    assert describe_checkout(repo / "sub") == ("sub", None, None)  # not a directory: no git


def test_a_subfolder_describes_the_repository(repo):
    (repo / "sub").mkdir()
    assert describe_checkout(repo / "sub") == ("proj", "main", None)


def test_worktree_under_claude_worktrees_names_the_main_project(repo):
    worktree = repo / ".claude" / "worktrees" / "lab_x"
    _git(repo, "worktree", "add", "-q", "-b", "lab_x", str(worktree))
    assert describe_checkout(worktree) == ("proj", "lab_x", "lab_x")


def test_detached_head_has_no_branch(repo):
    _git(repo, "checkout", "-q", "--detach")
    assert describe_checkout(repo) == ("proj", None, None)


def test_directory_outside_git_shows_only_its_name(tmp_path):
    assert describe_checkout(tmp_path) == (tmp_path.name, None, None)


def test_origin_html_escapes_every_part(tmp_path):
    folder = tmp_path / "<i>&x"
    folder.mkdir()
    html = render_origin("<script>alert(1)</script>", folder)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "<b>&lt;i&gt;&amp;x</b>" in html


def test_origin_shows_project_branch_and_label_in_order(repo):
    html = render_origin("Reviewer subagent", repo)
    assert html.index("proj") < html.index("main") < html.index("Reviewer subagent")


def test_origin_without_a_label_has_no_agent_span(repo):
    assert 'class="agent"' not in render_origin(None, repo)


def test_every_page_type_carries_the_origin_line():
    marker = '<div class="twb-origin"><b>p</b></div>'
    pages = {
        "ask": page.build_page(
            question="q",
            options=[],
            multi_select=False,
            allow_free_text=True,
            submit_url="http://127.0.0.1:1/s",
            origin=marker,
        ),
        "multi": page.build_multi_page(
            questions=[
                {"question": "q", "options": [], "multi_select": False, "allow_free_text": True}
            ],
            submit_url="http://127.0.0.1:1/s",
            origin=marker,
        ),
        "show": page.build_show_page(content="hi", origin=marker),
        "review": page.build_review_page(
            pages=[{"path": "a", "diff": "@@ -1 +1 @@\n-a\n+b\n"}],
            submit_url="http://127.0.0.1:1/s",
            origin=marker,
        ),
    }
    for name, html in pages.items():
        assert marker in html, name
        assert "__ORIGIN__" not in html, name


def test_requests_reject_a_bad_agent():
    bad = "two\nlines"
    with pytest.raises(InvalidAsk, match="agent"):
        AskRequest(question="q", options=[Option(id="a", label="A")], agent=bad).validated()
    with pytest.raises(InvalidShow, match="agent"):
        ShowRequest(content="c", agent=bad).validated()
    with pytest.raises(InvalidReview, match="agent"):
        ReviewRequest(
            pages=[ReviewPage(path="a", diff="@@ -1 +1 @@\n-a\n+b\n")], agent=bad
        ).validated()


def test_resume_takes_no_agent():
    with pytest.raises(InvalidAsk, match="resume"):
        AskRequest(resume="abc", agent="me").validated()


def test_a_resumed_ask_keeps_the_agent_label():
    from text_wall_breaker import ask

    steps = [ask.Question(question="q", options=[Option(id="a", label="A")])]
    draft = ask._save_draft(
        steps,
        "",
        multi=False,
        progress={"selected": ["a"], "free_text": ""},
        project=None,
        agent="Reviewer subagent",
    )
    assert draft is not None
    assert ask._resumed_request(AskRequest(resume=draft)).agent == "Reviewer subagent"


def test_hovering_the_origin_shows_all_of_it(repo):
    html = render_origin("Reviewer subagent", repo)
    assert 'title="proj \u203a main \u00b7 Reviewer subagent"' in html


def test_hover_text_is_escaped(tmp_path):
    html = render_origin('"><i>', tmp_path)
    assert 'title="' + tmp_path.name + " \u00b7 &quot;&gt;&lt;i&gt;" in html
    assert '"><i>' not in html


def test_detached_head_in_a_worktree_still_names_the_worktree(repo):
    worktree = repo / ".claude" / "worktrees" / "lab_x"
    _git(repo, "worktree", "add", "-q", "--detach", str(worktree))
    assert describe_checkout(worktree) == ("proj", None, "lab_x")
    html = render_origin(None, worktree)
    assert "worktree lab_x" in html


@pytest.mark.parametrize("path", ["a\0b", "~nouser-xyz/x"])
def test_describe_checkout_never_raises(path):
    project, branch, worktree = describe_checkout(Path(path))
    assert branch is None and worktree is None
    assert isinstance(project, str)


@pytest.mark.parametrize("agent", ["a\u2028b", "a\x0bb", "a\x85b"])
def test_every_line_break_counts_as_several_lines(agent):
    with pytest.raises(ValueError, match="several lines"):
        validated_agent(agent)


def test_validated_agent_raises_the_callers_error_type():
    with pytest.raises(InvalidShow, match="several lines"):
        validated_agent("a\nb", InvalidShow)


def test_a_label_equal_to_the_branch_does_not_style_the_branch_as_the_label(repo):
    html = render_origin("main", repo)
    assert html.count('class="agent"') == 1
    assert html.index("main") < html.index('class="agent"')
