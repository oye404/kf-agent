"""M25: AI turn eligibility (P0-2) — takeover / closed / rollout gating."""

from __future__ import annotations

from datetime import UTC, datetime

from kf_agent.agent.reply_eligibility import (
    ReplyDecision,
    can_reply,
    eligible_for_turn,
    normalized_rollout_percent,
    rollout_bucket,
    rollout_eligible,
)
from kf_agent.domain.conversation_status import ConversationStatus


class Row:
    """Attribute bag standing in for an ORM row."""

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def conv(**kwargs):
    base = dict(
        id=1,
        status=ConversationStatus.AI_SERVING,
        service_mode=3,
        handoff_at=None,
        current_assignee_id=None,
        channel_id=None,
    )
    base.update(kwargs)
    return Row(**base)


def agent(**kwargs):
    base = dict(id=5, status=0, service_mode=3, rollout_percent=0)
    base.update(kwargs)
    return Row(**base)


class TestCanReply:
    def test_ai_conversation_answers(self):
        decision = can_reply(conv(), agent())
        assert decision.allowed is True
        assert decision.reason == "ok"
        assert bool(decision) is True

    def test_missing_conversation(self):
        assert can_reply(None, agent()).reason == "conversation_missing"

    def test_closed_conversation(self):
        assert can_reply(conv(status=ConversationStatus.CLOSED), agent()).reason == "conversation_closed"

    def test_human_only_service_mode(self):
        assert can_reply(conv(service_mode=2), agent()).reason == "human_service"

    def test_handoff_blocks(self):
        assert can_reply(conv(handoff_at=datetime.now(UTC)), agent()).reason == "handoff"

    def test_assigned_blocks(self):
        assert can_reply(conv(current_assignee_id=9), agent()).reason == "assigned"

    def test_disabled_agent(self):
        assert can_reply(conv(), agent(status=1)).reason == "agent_disabled"

    def test_human_only_agent(self):
        assert can_reply(conv(), agent(service_mode=2)).reason == "agent_human_only"

    def test_no_agent_keeps_generic_answers(self):
        decision = can_reply(conv(), None)
        assert decision.allowed is True
        assert decision.reason == "no_agent"

    def test_decision_is_falsy_when_denied(self):
        assert bool(ReplyDecision(False, "closed")) is False


class TestRollout:
    def test_normalisation(self):
        # agent-desk: <=0 or >100 means "everyone".
        for value in (None, 0, -5, 101, 1000):
            assert normalized_rollout_percent(value) == 100
        assert normalized_rollout_percent(30) == 30
        assert normalized_rollout_percent(100) == 100

    def test_bucket_is_stable_and_bounded(self):
        first = rollout_bucket("channel=1;conversation=2;agent=3")
        second = rollout_bucket("channel=1;conversation=2;agent=3")
        assert first == second
        assert 0 <= first < 100
        assert rollout_bucket("channel=1;conversation=3;agent=3") != first

    def test_full_rollout_allows_everyone(self):
        for conversation_id in range(1, 50):
            assert rollout_eligible(
                conversation_id=conversation_id,
                channel_id=1,
                agent_id=1,
                agent_percent=0,
                channel_percent=0,
            )

    def test_bucket_boundary(self):
        # Deterministic: seed = channel=0;conversation=7;agent=3
        bucket = rollout_bucket("channel=0;conversation=7;agent=3")

        def eligible(percent: int) -> bool:
            return rollout_eligible(
                conversation_id=7,
                channel_id=None,
                agent_id=3,
                agent_percent=percent,
                channel_percent=100,
            )

        assert eligible(bucket + 1) is True
        assert eligible(bucket) is False

    def test_channel_percent_is_a_ceiling(self):
        # Agent says 100% but the channel only rolled out to 1%: excluded for
        # virtually every conversation (buckets are 0..99).
        excluded = [
            cid
            for cid in range(1, 60)
            if not rollout_eligible(
                conversation_id=cid,
                channel_id=2,
                agent_id=1,
                agent_percent=100,
                channel_percent=1,
            )
        ]
        assert len(excluded) > 50

    def test_eligible_for_turn_rollout_reason(self):
        bucket = rollout_bucket("channel=1;conversation=1;agent=5")
        assert eligible_for_turn(
            conv(channel_id=1), agent(rollout_percent=bucket + 1), Row(ai_agent_rollout_percent=100)
        ).reason == "ok"
        assert eligible_for_turn(
            conv(channel_id=1), agent(rollout_percent=bucket), Row(ai_agent_rollout_percent=100)
        ).reason == "rollout_excluded"

    def test_can_reply_failure_wins_over_rollout(self):
        decision = eligible_for_turn(
            conv(status=ConversationStatus.CLOSED), agent(), Row(ai_agent_rollout_percent=100)
        )
        assert decision.reason == "conversation_closed"
