from pathlib import Path
import re


def test_offline_rl_limitations_document_states_counterfactual_failure_and_controls():
    document = Path("docs/research/offline-rl-limitations-v1.md").read_text(encoding="utf-8").lower()
    document = re.sub(r"\s+", " ", document)
    for required in (
        "identifiable from",
        "not an observed return",
        "behavior policy",
        "positivity",
        "simulator counterfactual",
        "no valid ope",
        "zero behavior probability",
        "live capital",
    ):
        assert required in document



