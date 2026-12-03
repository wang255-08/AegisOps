from pathlib import Path

from aegisops.skill.skill import Skill


SKILL_FILE = Path(__file__).resolve().parents[2] / "defaults/plugins/skills/onboarding/SKILL.md"


def test_bundled_onboarding_skill_is_vendor_neutral_and_does_not_collect_credentials():
    parsed = Skill._parse_skill_md(str(SKILL_FILE))
    assert parsed is not None
    assert parsed.name == "onboarding"
    content = SKILL_FILE.read_text(encoding="utf-8")
    assert "模型清单" in content
    assert "不要收集、回显或验证密钥" in content
    assert "threatbook" not in content.lower()
    assert "微步" not in content
