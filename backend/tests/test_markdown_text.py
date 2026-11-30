"""Title rules for what a person reads: chat and Work titles made from a first message, and the marks removed from a title.
Pure functions (semechka.mdtext). Page marks (¶) are handled in the browser only (web/src/lib/mdfix.ts)."""
import pytest

from semechka.mdtext import auto_title, plain_line, plain_title



# ---- titles ---------------------------------------------------------------------------------------------------------------

def test_a_title_loses_its_markdown_marks_and_keeps_its_words():
    assert plain_title("# Plan for **Q3**") == "Plan for Q3"
    assert plain_title("*Notes* on __two pumps__") == "Notes on two pumps"
    assert plain_title("*Notes* on __pumps__") == "Notes on __pumps__"


def test_file_and_module_names_with_double_underscores_are_never_changed():
    # the same examples as web/src/lib/mdfix.test.ts; a file name must keep every character
    for s in ["__init__.py", "open __init__.py now", "__main__", "src/__init__.py", "obj.__class__"]:
        assert plain_title(s) == s, s
    assert plain_title("Saving __notes__ to disk") == "Saving __notes__ to disk"
    assert plain_title("Saving __two words__ to disk") == "Saving two words to disk"
    assert plain_title("Use `pip install` today") == "Use pip install today"
    assert plain_title("See [the docs](https://example.org/a) now") == "See the docs now"
    assert plain_title("**Price:**12 EUR") == "Price:12 EUR"


def test_names_and_sums_that_look_like_markdown_stay_as_they_are():
    for s in ["C# notes", "#123 done", "#hashtag", "my_file_name", "2 * 3 * 4", "**kwargs", "a \\*escaped\\* star"]:
        assert plain_title(s) == s, s


def test_a_title_that_would_be_empty_keeps_its_original_text():
    assert plain_title("## ") == "## "
    assert plain_title("**") == "**"


def test_a_real_pilcrow_inside_a_title_is_kept():
    assert plain_title("Section ¶ 4 of the act") == "Section ¶ 4 of the act"


def test_a_chat_title_is_made_from_the_first_seven_words_after_its_marks_are_removed():
    assert auto_title("**Heat pump** market sizing for Germany in 2026 and beyond please", 7, 80, "Conversation") == \
        "Heat pump market sizing for Germany in"
    assert auto_title("   ", 7, 80, "Conversation") == "Conversation"


def test_a_work_title_is_cut_to_sixty_characters_without_a_word_limit():
    t = auto_title("word " * 40, None, 60)
    assert len(t) <= 60 and t.startswith("word word")


def test_a_title_never_starts_with_a_half_bold_run_from_a_cut():
    # the first seven words end inside the bold run: marks are removed before the cut, so no stars are left
    t = auto_title("**one two three four five six seven** eight nine", 7, 80, "Conversation")
    assert "*" not in t and t.startswith("one two three four five six seven")


# The same examples as web/src/lib/mdfix.test.ts (the web copy of plainLine): file patterns and maths keep their stars.
PLAIN_EXAMPLES = [
    ("**/*.md", "**/*.md"),
    ("src/**/x.ts", "src/**/x.ts"),
    ("**/*.ts and **/*.js", "**/*.ts and **/*.js"),
    ("lib/**/a and src/**/b", "lib/**/a and src/**/b"),
    ("*.md,*.ts", "*.md,*.ts"),
    ("tests/**", "tests/**"),
    ("__init__.py", "__init__.py"),
    ("__main__.py", "__main__.py"),
    ("**kwargs", "**kwargs"),
    ("f(**a, **b)", "f(**a, **b)"),
    ("*args and **kwargs", "*args and **kwargs"),
    ("2 * 3 * 4", "2 * 3 * 4"),
    ("C#", "C#"),
    ("#123", "#123"),
    ("glob **/*.md and src/**/x.ts", "glob **/*.md and src/**/x.ts"),
    ("**two words**", "two words"),
    ("**Key findings for 2026** and more", "Key findings for 2026 and more"),
    ("**Label:**text", "Label:text"),
    ("**Pros**/**Cons**", "Pros/Cons"),
    ("**/api/users** endpoint", "/api/users endpoint"),
    ("*italic*", "italic"),
    ("__two words__", "two words"),
    ("# Heading", "Heading"),
    ("Match src/**/*.ts with **bold** text", "Match src/**/*.ts with bold text"),
    ("**word**text", "wordtext"),
    ("**Step 1**Do this", "Step 1Do this"),
    ("pre**bold**post", "preboldpost"),
    ("**Привет**мир", "Приветмир"),
    ("***both***", "both"),
    ("**Bold *and italic* text** here", "Bold and italic text here"),
    ("**a * b** c", "a * b c"),
    ("这是**重点**内容", "这是重点内容"),
    ("*one*two", "onetwo"),
    ("**Q3**-plan", "Q3-plan"),
    ("**Total cost is 5**kg", "Total cost is 5kg"),
    ("**단어**는", "단어는"),
]


@pytest.mark.parametrize("text, want", PLAIN_EXAMPLES)
def test_plain_line_matches_the_web_copy_on_every_example(text, want):
    assert plain_line(text) == want


def _fastest(text):
    import time
    plain_line(text)  # warm up
    best = float("inf")
    for _ in range(5):
        t0 = time.perf_counter()
        plain_line(text)
        best = min(best, time.perf_counter() - t0)
    return best


def test_plain_line_is_linear_on_long_text():
    # 20k against 80k characters: linear is about 4 times slower, quadratic about 16; the fastest of five runs is the work itself
    assert _fastest("x**y " * 16000) / _fastest("x**y " * 4000) < 8
