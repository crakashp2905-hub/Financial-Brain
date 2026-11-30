from pathlib import Path
import re


def test_conditional_td3_bc_bcq_no_go_has_data_and_compute_basis():
    text = Path("docs/research/continuous-offline-allocation-no-go-v1.md").read_text(encoding="utf-8")
    text = re.sub(r"\s+", " ", text).lower()
    for phrase in (
        "do not implement td3+bc or bcq yet",
        "no populated, end-to-end offline-rl behavior cohort",
        "finite `hold/enter/reduce/exit/cash` action set",
        "no continuous allocation behavior policy or support model",
        "no continuous-rl compute/profile study",
        "correct outcome is no-go",
    ):
        assert phrase in text

