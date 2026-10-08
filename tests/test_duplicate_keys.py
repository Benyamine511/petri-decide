"""Phase 3, point 5 : une clé en double dans la configuration est refusée.

Avant 0.3.1, ``yaml.safe_load`` gardait silencieusement la dernière occurrence : deux
transitions ``finish`` donnaient une seule transition, celle de la fin du fichier.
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
    with pytest.raises(ConfigError) as info:
        load_config(path)
    message = str(info.value)
    assert "clé en double 'finish'" in message
    assert "ligne 7, colonne 5" in message and "première occurrence ligne 6" in message


def test_duplicate_nested_yaml_key(tmp_path):
    path = tmp_path / "wf.yml"
    path.write_text("a:\n  b: 1\n  c: 2\n  b: 3\n")
    with pytest.raises(ConfigError, match=r"clé en double 'b' \(ligne 4"):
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
    with pytest.raises(ConfigError, match="clé en double 'places'"):
        read_config_file(path)


def test_invalid_yaml_reports_line_and_column(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("a: 1\nb: [1, 2\nc: 3\n")
    with pytest.raises(ConfigError, match=r"YAML invalide .*ligne \d+, colonne \d+"):
        read_config_file(path)
