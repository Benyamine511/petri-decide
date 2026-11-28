"""Phase 3, item 5: a duplicate key in the configuration is refused.

In 0.3.0, ``yaml.safe_load`` silently kept the last occurrence: two ``finish``
transitions gave a single transition, the one at the end of the file.
"""

from __future__ import annotations

import pytest

from petri_decide import ConfigError, load_config
from petri_decide.config.loader import read_config_file

DUPLICATE = """\
net:
  places: [request, done, rejected]
  initial: {request: 1}
  terminal: [done, rejected]
  transitions:
    finish: {pre: {request: 1}, post: {rejected: 1}}
    finish: {pre: {request: 1}, post: {done: 1}}
"""


def test_duplicate_yaml_key_is_refused_with_its_position(tmp_path):
    path = tmp_path / "wf.yaml"
    path.write_text(DUPLICATE)
    with pytest.raises(ConfigError, match="duplicate key 'finish'") as info:
        load_config(path)
    message = str(info.value)
    assert "duplicate key 'finish'" in message
    assert "line 7, column 5" in message and "first occurrence line 6" in message


def test_duplicate_nested_yaml_key(tmp_path):
    path = tmp_path / "wf.yml"
    path.write_text("a:\n  b: 1\n  c: 2\n  b: 3\n")
    with pytest.raises(ConfigError, match=r"duplicate key 'b' \(line 4"):
        read_config_file(path)


def test_same_key_in_different_mappings_and_merge_keys_are_fine(tmp_path):
    path = tmp_path / "ok.yaml"
    path.write_text(
        "base: &base {pre: 1, post: 2}\nx: {pre: 1}\ny: {pre: 1}\nz:\n  <<: *base\n  post: 3\n"
    )
    assert read_config_file(path)["z"] == {"pre": 1, "post": 3}


def test_duplicate_json_key_is_refused(tmp_path):
    path = tmp_path / "wf.json"
    path.write_text('{"net": {"places": ["a"], "places": ["b"]}}')
    with pytest.raises(ConfigError, match="duplicate key 'places'"):
        read_config_file(path)


def test_invalid_yaml_reports_line_and_column(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("a: 1\nb: [1, 2\nc: 3\n")
    with pytest.raises(ConfigError, match=r"invalid YAML .*line \d+, column \d+"):
        read_config_file(path)
