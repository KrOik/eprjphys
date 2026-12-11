"""The UI rule catalog covers every sign-off finding emitted by CI."""

import re

from eprjphys.report.rule_catalog import get_rule, rule_catalog_as_dict
from eprjphys.vcs.ci_runner import _RULE_DESCRIPTIONS


def test_ci_rule_catalog_has_chinese_guidance_and_resolves_aliases() -> None:
    catalog = rule_catalog_as_dict()
    codes = {rule["code"] for rule in catalog["rules"]}
    assert set(_RULE_DESCRIPTIONS) <= codes
    for code in _RULE_DESCRIPTIONS:
        rule = get_rule(code)
        assert rule is not None
        for field in (rule.name, rule.why, rule.fix_hint):
            assert re.search(r"[一-龥]", field)
            assert not re.search(r"[a-z]+_[a-z_]+|[a-z]+(?: [a-z]+){3,}", field)
    assert get_rule("PHY_IR_DROP_MAX") == get_rule("GATE_MAX_IR_DROP_MV")
    assert get_rule("DRC_MIN_TRACE_WIDTH") == get_rule("CONSTRAINT_MIN_TRACE_WIDTH")
