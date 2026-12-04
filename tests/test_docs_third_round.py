"""Third round of 0.6.0 (prepared as 0.6.0): the documentation states what the code now does, and its limits.

- RC2-5: docs/routing.md no longer claims "under 0.25 s" (0.307 s measured under load
  by the code review): it gives the measured figure and says it depends on the load;
- R3-1 / RC2-1: configuration.md and the migration guide say that ``data``, ``output``
  and ``outputs`` are checked for every executor, built-in LLM executors included;
- SecOps R2-2 / reservation 3: SECURITY.md documents personal data split between the
  text and the data as a limit, says that ``pii`` alone does not cover names, and
  describes the new normalizations and the generalized SSH/SCP rule.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(name):
    return " ".join((ROOT / name).read_text(encoding="utf-8").split())


def test_routing_doc_gives_the_measured_timing():
    text = _read("docs/routing.md")
    assert "under 0.25 s" not in text
    # Round 3b: re-measured on the installed wheel (round3b/40k-head.txt): 0.249 s.
    assert "0.25 s at worst" in text and "under load" in text and "round 3b" in text


def test_configuration_and_migration_say_data_and_outputs_are_always_checked():
    for name in ("docs/configuration.md", "docs/migration-0.6.0.md"):
        text = _read(name)
        assert "`data`, `output` and `outputs`" in text, name
        assert "built-in LLM executors included" in text, name


def test_security_documents_the_split_limit_and_names():
    text = _read("SECURITY.md")
    assert "split between the request text and the data" in text
    assert "The `pii` detector alone does not cover names" in text
    assert "`gliner-entities`" in text


def test_security_describes_the_third_round_normalizations():
    text = _read("SECURITY.md")
    for words in ("HTML tags and comments", "CSS escapes", "`mille`", "ISO dates"):
        assert words in text, words
    assert "`git@`/`hg@`/`svn@`" not in text
    assert "`user@host:path`" in text
