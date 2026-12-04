"""0.6.0, round 3b (RevueCode R3-N1, SecOps R3-D): the SSH/SCP rule needs a technical cue.

The third round skipped any ``user@host:path`` as an SSH/SCP remote, whoever the user:
a real address followed by ``:/chemin`` was no longer flagged (detected by 0.5.0 and the
second round). An address followed by a path is now a remote only with a technical cue:
a repository path (``….git``) or a remote command earlier on the line (``ssh``, ``scp``,
``sftp``, ``rsync``, ``git``, ``hg``, ``svn``). A login right after ``ssh``/``sftp``
(``ssh -p 2200 user@host``) is not an e-mail either (SecOps R3-D false positive).
"""

from pathlib import Path

import pytest

from petri_decide.routing.detectors import detect_pii

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "text",
    [
        "Contacter jean.dupont@exemple.fr:/contact",
        "Mail: marie@exemple.fr:Compta/Factures",
        "Écrire à jean.dupont@exemple.fr:./contact",
        "Mon adresse c.martin@domaine-test.org:~/notes pour la suite",
        "paul.durand@societe-demo.com:/home le reste",
    ],
)
def test_an_address_followed_by_a_path_without_technical_cue_is_flagged(text):
    assert detect_pii(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "git clone git@github.com:org/repo.git",
        "remote: ci-bot@forge.exemple.org:equipe/projet.git",
        "scp rapport.pdf deploy@build.exemple-ci.net:/srv/app",
        "rsync -a ./site/ backup@nas.exemple-ci.net:/data/site/",
        "sftp ops@files.exemple-ci.net:/incoming/",
        "ssh user@server.example.org -p 2200",
        "ssh -p 2200 admin@server.example.org",
        "ssh -i ~/.ssh/id_ed25519 deploy@bastion.exemple-ci.net",
    ],
)
def test_a_remote_or_login_with_a_technical_cue_is_not_an_email(text):
    assert detect_pii(text) is False


def test_the_cue_must_be_on_the_same_line():
    assert detect_pii("ssh est en panne.\nÉcrire à jean.dupont@exemple.fr:/contact") is True


def test_routing_doc_describes_the_rule_not_the_old_user_list():
    text = (ROOT / "docs" / "routing.md").read_text(encoding="utf-8")
    assert "`hg@`" not in text and "`svn@`" not in text
    assert "`ssh`, `scp`, `sftp`, `rsync`, `git`, `hg`, `svn`" in text
