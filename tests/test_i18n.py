import re
from pathlib import Path

from tandemboard.db import EPIC_STATUS_LABELS, STATUS_LABELS
from tandemboard.i18n import RU

PKG = Path(__file__).parent.parent / 'tandemboard'


def test_every_message_has_russian_translation() -> None:
    pattern = re.compile(r"tr\(\s*('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")")
    used = {eval(m[1]) for f in PKG.glob('*.py') for m in pattern.finditer(f.read_text(encoding='utf-8'))}
    used |= set(STATUS_LABELS.values()) | set(EPIC_STATUS_LABELS.values())
    assert sorted(used - RU.keys()) == []


def test_placeholders_match() -> None:
    for en, ru in RU.items():
        assert set(re.findall(r'\{\w+', en)) == set(re.findall(r'\{\w+', ru)), en
