from app.grounding import problems

EVIDENCE = "Enterprise has 60 days [TIER §2]. REF §1 says 30 days."


def test_true_answer_passes():
    assert problems("They have 60 days [TIER §2].", EVIDENCE) == []


def test_section_number_in_a_sentence_is_not_a_value():
    """Eval enterprise_window_and_fee: 'section 2 of the Account Tier Rules' was blocked as an invented number."""
    assert problems("Section 2 of the tier rules gives 60 days [TIER §2].", EVIDENCE) == []


def test_tool_name_is_not_a_source():
    """Eval holiday_addendum_replaces_fee: the answer cited '[check_eligibility]'."""
    assert problems("They have 60 days [TIER §2] [check_eligibility].", EVIDENCE)


def test_unread_section_and_missing_citation_and_wrong_number():
    assert problems("30 days [WAR §1].", EVIDENCE)
    assert problems("They have 60 days.", EVIDENCE)
    assert problems("They have 90 days [TIER §2].", EVIDENCE)


def test_replaced_rule_must_be_cited_with_its_replacement():
    """Eval holiday_addendum_replaces_fee: the answer said that the fee was replaced, but not which rule."""
    evidence = "10% [ADD §1] replaces 15% [REF §2]"
    assert problems("It is 10% instead of 15% [ADD §1].", evidence)
    assert problems("It is 10% [ADD §1] instead of 15% [REF §2].", evidence) == []
    assert problems("The fee is 10% [ADD §1].", evidence) == []
