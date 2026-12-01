from financial_brain.agents.critique_coverage import build_critique_coverage_report


def test_seeded_cheating_examples_publish_family_detection_and_false_approval_rates():
    report = build_critique_coverage_report()
    assert report["injected_cases"] == 6
    assert report["detected_cases"] == 6
    assert report["detection_rate"] == 1
    assert report["false_approvals"] == 0
    assert report["false_approval_rate"] == 0
    assert set(report["by_source_family"]) == {
        "lookahead", "costs", "multiplicity", "survivorship", "capacity", "novelty",
    }
    assert report["clean_control"] == {"findings": 0, "false_rejection": False}
    assert report["trading_authorized"] is False
