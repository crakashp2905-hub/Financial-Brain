from pathlib import Path


def test_behavior_dataset_adequacy_document_classifies_every_learning_mode():
    document = Path("docs/edge-program/learning-behavior-dataset-adequacy-v1.md").read_text(
        encoding="utf-8"
    )

    for required_section in (
        "### Supervised prediction",
        "### Contextual bandits",
        "### Offline RL and sequential OPE",
        "no durable paper cohort is evidenced",
        "none currently evidenced as a populated, end-to-end dataset",
        "Replay traces and synthetic fixtures",
        "source/lineage and chronological split gates",
    ):
        assert required_section in document
