"""A markdown link keeps its URL in the terminal render (gh #228).

``[the release page](https://...)`` used to render as only the underlined text, so the
user could not see where it pointed; under NO_COLOR / TERM=dumb nothing showed a link
was there at all. It now renders as ``text (url)``, as Rich does.
"""

import pytest

from langstage_cli import cli

URL = "https://github.com/org/proj/releases/tag/v2.1.0"


def test_the_url_follows_the_text():
    out = cli.render_markdown(f"Download it from [the release page]({URL}).")
    assert out == f"Download it from {cli.UNDERLINE}the release page{cli.RESET} ({URL})."


def test_plain_text_when_color_is_off(monkeypatch):
    for name in ("RESET", "BOLD", "DIM", "ITALIC", "UNDERLINE", "CYAN"):
        monkeypatch.setattr(cli, name, "")
    out = cli.render_markdown(f"Download it from [the release page]({URL}).")
    assert out == f"Download it from the release page ({URL})."
    assert "\x1b" not in out


@pytest.mark.parametrize("text", [URL, f" {URL} "])
def test_a_link_whose_text_is_its_url_shows_it_once(text):
    out = cli.render_markdown(f"See [{text}]({URL}).")
    assert out.count(URL) == 1


def test_parentheses_in_the_url_survive():
    url = "https://en.wikipedia.org/wiki/Merge_sort_(algorithm)"
    assert f"({url})" in cli.render_markdown(f"[Merge sort]({url})")


def test_an_escaped_char_in_the_url_is_shown_literally():
    out = cli.render_markdown(r"[x](https://a.b/c\_d)")
    assert "(https://a.b/c_d)" in out
    assert "\x00" not in out


def test_two_links_on_one_line():
    out = cli.render_markdown("[a](https://a.example) and [b](https://b.example)")
    assert "(https://a.example)" in out and "(https://b.example)" in out


def test_a_link_inside_bold_keeps_the_bold_for_the_url():
    out = cli.render_markdown("**see [docs](https://x.y) now**")
    assert "(https://x.y)" in out
    assert out.endswith(f" now{cli.RESET}")
