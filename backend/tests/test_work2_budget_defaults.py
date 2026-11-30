"""Work 0.22.9: the run limits in the settings registry and in journal.Limits are the same numbers, and the new defaults are
7 000 000 tokens, 7 200 s and 750 tool calls. Saved settings are not read here: an existing deployment keeps its values."""
from semechka.settings_reg import DEFS
from semechka.work.journal import Limits

NEW = {"work2.budget_tokens": 7_000_000, "work2.budget_wall_s": 7200, "work2.budget_tool_calls": 750}
OLD = {"work2.budget_tokens": 2_000_000, "work2.budget_wall_s": 3600, "work2.budget_tool_calls": 300}


def _default(key: str):
    return next(d.default for d in DEFS if d.id == key)


def test_registry_defaults_are_the_new_limits():
    assert {k: _default(k) for k in NEW} == NEW


def test_journal_limits_match_the_registry_defaults():
    lim = Limits()
    assert lim.tokens == _default("work2.budget_tokens")
    assert lim.wall_s == _default("work2.budget_wall_s")
    assert lim.tool_calls == _default("work2.budget_tool_calls")


def test_the_old_limits_are_still_valid_settings():
    # saved runs and saved settings may hold the 0.22.6 values: they stay within the registry's bounds
    for k, v in OLD.items():
        d = next(x for x in DEFS if x.id == k)
        assert d.min <= v <= d.max, k


# ---- 0.22.9 points 6 and 8: prompts ------------------------------------------------------------------------------------------
def test_the_research_playbook_mentions_list_files_only_when_that_tool_is_offered():
    from semechka.work import research_prompts
    assert "list_files" not in research_prompts.lead_playbook("standard")          # a simple chat: no list_files
    assert "list_files" in research_prompts.lead_playbook("standard", list_files=True)


def test_no_prompt_or_tool_mentions_append_any_more():
    import pathlib
    import semechka.work as w
    root = pathlib.Path(w.__file__).parent
    for name in ("prompts.py", "research_prompts.py", "deps2.py", "tools/core.py", "runner.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "append=true" not in text and "APPEND_MAX_BYTES" not in text and '"append"' not in text, name


def test_the_research_save_cadence_is_every_three_sources_in_numbered_parts():
    from semechka.work import research_prompts
    text = research_prompts.researcher_system()
    assert "about every 3 sources" in text and "numbered" in text and "never overwrite another file" in text
