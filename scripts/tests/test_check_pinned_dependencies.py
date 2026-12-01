"""Unit tests for the dependency policy check."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from check_pinned_dependencies import (  # noqa: E402
    EXEMPT_FROM_EXACT_PIN,
    policy_violations,
)

WORKSPACE = {"dash0-opentelemetry-pyproto"}


def violations_for(dependencies, closure=None):
    return policy_violations({"dependencies": dependencies}, WORKSPACE, closure or {})


def violations_for_extra(requirements, dependencies=None, closure=None):
    return policy_violations(
        {
            "dependencies": dependencies or [],
            "optional-dependencies": {"instruments": requirements},
        },
        WORKSPACE,
        closure or {},
    )


def violations_for_pinned_extra(dependencies, pinned, closure=None):
    return policy_violations(
        {"dependencies": dependencies, "optional-dependencies": {"pinned": pinned}},
        WORKSPACE,
        closure or {},
    )


def test_an_exact_pin_satisfies_the_policy():
    assert violations_for(["opentelemetry-api == 1.45.2"]) == []


def test_a_range_is_rejected_for_a_name_with_no_exemption():
    problems = violations_for(["opentelemetry-api >= 1.45.2"])
    assert len(problems) == 1
    assert "not pinned to an exact version" in problems[0]


def test_a_support_library_pinned_in_the_extra_satisfies_the_policy():
    assert (
        violations_for_pinned_extra(
            ["wrapt"], ["wrapt == 1.17.3"], closure={"wrapt": "1.17.3"}
        )
        == []
    )


def test_an_exact_pin_on_a_support_library_in_dependencies_is_rejected():
    # The regression of #150: an application with another wrapt then cannot
    # install the distribution, or is silently downgraded to this one.
    problems = violations_for_pinned_extra(
        ["wrapt == 1.17.3"], ["wrapt == 1.17.3"], closure={"wrapt": "1.17.3"}
    )
    assert len(problems) == 1
    assert "must carry no version here (expected 'wrapt')" in problems[0]


def test_a_range_on_a_support_library_in_dependencies_is_rejected():
    problems = violations_for_pinned_extra(
        ["wrapt >= 1.0, < 3"], ["wrapt == 1.17.3"], closure={"wrapt": "1.17.3"}
    )
    assert len(problems) == 1
    assert "must carry no version here" in problems[0]


def test_a_support_library_missing_from_the_extra_is_rejected():
    problems = violations_for_pinned_extra(["wrapt"], [], closure={"wrapt": "1.17.3"})
    assert any("is not pinned in the [pinned] extra" in p for p in problems)


def test_a_range_in_the_pinned_extra_is_rejected():
    problems = violations_for_pinned_extra(["wrapt"], ["wrapt >= 1.17.3"])
    assert any(
        p.startswith("[pinned]:") and "not pinned to an exact version" in p
        for p in problems
    )


def test_a_pin_in_the_extra_must_be_declared_in_dependencies_too():
    problems = violations_for_pinned_extra([], ["wrapt == 1.17.3"])
    assert len(problems) == 1
    assert "not declared without a version in dependencies" in problems[0]


def test_a_closure_entry_resolving_away_from_its_extra_pin_is_a_violation():
    problems = violations_for_pinned_extra(
        ["wrapt"], ["wrapt == 1.17.3"], closure={"wrapt": "2.5.2"}
    )
    assert len(problems) == 1
    assert "wrapt resolves to 2.5.2" in problems[0]


def test_a_workspace_member_needs_no_pin():
    assert violations_for(["dash0-opentelemetry-pyproto"]) == []


def test_an_exempt_name_must_carry_the_specifier_the_table_gives():
    required, _ = EXEMPT_FROM_EXACT_PIN["pyyaml"]
    assert violations_for([f"pyyaml {required}"]) == []


def test_an_exempt_name_without_its_specifier_is_rejected():
    problems = violations_for(["pyyaml"])
    assert len(problems) == 1
    assert "must be declared as 'pyyaml >=5.1'" in problems[0]


def test_an_exempt_name_with_a_different_specifier_is_rejected():
    problems = violations_for(["pyyaml == 6.0.3"])
    assert len(problems) == 1
    assert "must be declared as 'pyyaml >=5.1'" in problems[0]


def test_whitespace_in_the_declared_specifier_does_not_matter():
    assert violations_for(["pyyaml>=5.1"]) == []
    assert violations_for(["pyyaml  >=  5.1"]) == []


def test_the_rejection_message_carries_the_reason_from_the_table():
    _, reason = EXEMPT_FROM_EXACT_PIN["pyyaml"]
    assert reason in violations_for(["pyyaml"])[0]


def test_an_exempt_name_is_skipped_by_the_closure_check():
    assert violations_for(["pyyaml >=5.1"], {"pyyaml": "6.0.3"}) == []


def test_an_exempt_name_in_an_extra_must_also_carry_the_table_specifier():
    required, _ = EXEMPT_FROM_EXACT_PIN["asyncclick"]
    assert violations_for_extra([f"asyncclick {required}"]) == []


def test_an_exempt_name_in_an_extra_with_a_different_specifier_is_rejected():
    problems = violations_for_extra(["asyncclick ~= 9.0"])
    assert len(problems) == 1
    assert problems[0].startswith("[instruments]:")
    assert "must be declared as 'asyncclick ~=8.0'" in problems[0]


def test_an_exempt_name_in_an_extra_without_its_specifier_is_rejected():
    problems = violations_for_extra(["asyncclick"])
    assert len(problems) == 1
    assert "must be declared as 'asyncclick ~=8.0'" in problems[0]


def test_an_exact_pin_in_an_extra_still_satisfies_the_policy():
    assert violations_for_extra(["psutil == 7.2.2"]) == []


def test_a_range_in_an_extra_for_a_name_with_no_exemption_is_rejected():
    problems = violations_for_extra(["psutil >= 7.2.2"])
    assert len(problems) == 1
    assert "neither pinned to an exact version" in problems[0]


def test_an_extra_re_referencing_a_base_pin_needs_no_pin_of_its_own():
    assert (
        violations_for_extra(
            ["opentelemetry-sdk"],
            dependencies=["opentelemetry-sdk == 1.45.2"],
            closure={"opentelemetry-sdk": "1.45.2"},
        )
        == []
    )


def test_a_closure_entry_missing_from_dependencies_is_a_violation():
    problems = violations_for([], {"psutil": "7.2.2"})
    assert len(problems) == 1
    assert "pulled in transitively" in problems[0]


def test_a_closure_entry_resolving_away_from_its_pin_is_a_violation():
    problems = violations_for(
        ["opentelemetry-api == 1.45.1"], {"opentelemetry-api": "1.45.2"}
    )
    assert len(problems) == 1
    assert "resolves to 1.45.2" in problems[0]
