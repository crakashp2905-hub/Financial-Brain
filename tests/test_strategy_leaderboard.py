from datetime import datetime, timezone

import pytest

from financial_brain.research.strategy_leaderboard import LeaderboardError, ResearchLeaderboard


AT = datetime(2026, 11, 30, tzinfo=timezone.utc)
SRC = "a" * 64
RESULT = "b" * 64


def test_leaderboard_tracks_exclusive_current_lifecycle_states(tmp_path):
    with ResearchLeaderboard(tmp_path / "leaderboard.sqlite") as board:
        rejected = "1" * 64
        inconclusive = "2" * 64
        positive = "3" * 64
        proposed = "4" * 64
        for candidate in (rejected, inconclusive, positive, proposed):
            board.propose(candidate_sha256=candidate, family_id="intraday", source_sha256=SRC,
                          proposed_at=AT)
        board.reject_without_trial(candidate_sha256=rejected, reason="cost ceiling", evidence_sha256=RESULT,
                                   rejected_at=AT)
        board.mark_trained(candidate_sha256=inconclusive, artifact_sha256=RESULT, trained_at=AT)
        board.record_outcome(candidate_sha256=inconclusive, disposition="INCONCLUSIVE",
                             result_sha256=RESULT, recorded_at=AT)
        board.mark_trained(candidate_sha256=positive, artifact_sha256=RESULT, trained_at=AT)
        board.record_outcome(candidate_sha256=positive, disposition="PROVISIONALLY_POSITIVE",
                             result_sha256=RESULT, recorded_at=AT)

        report = board.report(generated_at=AT)
        assert report["candidate_count"] == 4
        assert report["counts"] == {
            "PROPOSED": 1, "REJECTED_WITHOUT_TRIAL": 1, "TRAINED": 0,
            "INCONCLUSIVE": 1, "PROVISIONALLY_POSITIVE": 1, "FAILED": 0,
        }
        assert report["interpretation"]["provisionally_positive"].startswith("not a promotion")
        assert board.audit()


def test_leaderboard_fails_closed_on_invalid_transition_or_duplicate(tmp_path):
    with ResearchLeaderboard(tmp_path / "leaderboard.sqlite") as board:
        candidate = "5" * 64
        board.propose(candidate_sha256=candidate, family_id="swing", source_sha256=SRC, proposed_at=AT)
        with pytest.raises(LeaderboardError, match="already been proposed"):
            board.propose(candidate_sha256=candidate, family_id="swing", source_sha256=SRC, proposed_at=AT)
        with pytest.raises(LeaderboardError, match="requires a trained"):
            board.record_outcome(candidate_sha256=candidate, disposition="FAILED",
                                 result_sha256=RESULT, recorded_at=AT)


def test_provisionally_positive_state_never_implies_promotion(tmp_path):
    with ResearchLeaderboard(tmp_path / "leaderboard.sqlite") as board:
        candidate = "6" * 64
        board.propose(candidate_sha256=candidate, family_id="options", source_sha256=SRC, proposed_at=AT)
        board.mark_trained(candidate_sha256=candidate, artifact_sha256=RESULT, trained_at=AT)
        board.record_outcome(candidate_sha256=candidate, disposition="PROVISIONALLY_POSITIVE",
                             result_sha256=RESULT, recorded_at=AT)
        row = board.candidates()[0]
        assert row.state == "PROVISIONALLY_POSITIVE"
        report = board.report(generated_at=AT)
        assert report["candidates"][0]["state"] == "PROVISIONALLY_POSITIVE"
