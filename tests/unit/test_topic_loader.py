"""单元测试：议题加载器的契约校验（claim 级核验、challenge_groups、E4 覆盖）。"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app import topic_loader


BASE = json.loads(
    (Path(__file__).resolve().parent.parent / "fixtures" / "topics" / "fx-binary" / "topic.json").read_text(encoding="utf-8")
)


def load(mutator=None):
    data = copy.deepcopy(BASE)
    if mutator:
        mutator(data)
    return topic_loader.validate_topic_dict(data)


def test_fixture_is_valid():
    out = load()
    assert [o["key"] for o in out["options"]] == ["support", "oppose", "undecided"]
    assert out["options"][-1]["kind"] == "defer"


@pytest.mark.parametrize("verification", ["pending", "disputed", "unverifiable"])
def test_import_accepts_unverified_fact_states(verification):
    def mutate(d):
        c = d["claims"][0]
        c["verification"] = verification
        if verification == "disputed":
            c["source_refs"].append({"source_id": "s2", "locator": "第 3 段"})

    assert load(mutate)["claims"][0]["verification"] == verification


def test_import_rejects_verified_fact():
    """verified 只能由人工审核人在发布时写入，导入时一律拒绝。"""
    with pytest.raises(topic_loader.TopicValidationError, match="verified"):
        load(lambda d: d["claims"][0].update(verification="verified"))


def test_publish_path_may_accept_verified():
    data = copy.deepcopy(BASE)
    data["claims"][0]["verification"] = "verified"
    out = topic_loader.validate_topic_dict(data, allow_verified=True)
    assert out["claims"][0]["verification"] == "verified"


@pytest.mark.parametrize("kind", ["opinion", "assumption"])
def test_non_fact_claims_are_not_applicable(kind):
    def mutate(d):
        claim = next(c for c in d["claims"] if c["kind"] == kind)
        claim["verification"] = "pending"

    with pytest.raises(topic_loader.TopicValidationError):
        load(mutate)


def test_opinion_requires_holder():
    with pytest.raises(topic_loader.TopicValidationError, match="holder"):
        load(lambda d: next(c for c in d["claims"] if c["kind"] == "opinion").update(holder=""))


def test_assumption_requires_basis():
    with pytest.raises(topic_loader.TopicValidationError, match="basis"):
        load(lambda d: next(c for c in d["claims"] if c["kind"] == "assumption").update(basis=""))


def test_disputed_needs_two_sources_or_note():
    def only_one(d):
        c = next(c for c in d["claims"] if c["id"] == "fact-disputed")
        c["source_refs"] = c["source_refs"][:1]
        c["dispute_note"] = ""

    with pytest.raises(topic_loader.TopicValidationError, match="disputed"):
        load(only_one)


def test_disputed_with_note_is_enough():
    def one_and_note(d):
        c = next(c for c in d["claims"] if c["id"] == "fact-disputed")
        c["source_refs"] = c["source_refs"][:1]

    assert load(one_and_note)["claims"][1]["dispute_note"]


def test_source_ref_is_id_and_locator_only():
    def extra(d):
        d["claims"][0]["source_refs"][0]["verified"] = True

    out = load(extra)
    assert out["claims"][0]["source_refs"][0] == {"source_id": "s1", "locator": "第 2 段"}


def test_unknown_source_ref_rejected():
    with pytest.raises(topic_loader.TopicValidationError, match="不存在的来源"):
        load(lambda d: d["claims"][0]["source_refs"][0].update(source_id="nope"))


def test_bad_check_level_rejected():
    with pytest.raises(topic_loader.TopicValidationError, match="check_level"):
        load(lambda d: d["claims"][0].update(check_level="skimmed"))


def test_counter_group_requires_stance_targets():
    def untargeted(d):
        next(g for g in d["challenge_groups"] if g["stage"] == "counter_argument")["target_option_ids"] = []

    with pytest.raises(topic_loader.TopicValidationError, match="target_option_ids"):
        load(untargeted)


def test_counter_group_cannot_target_undecided():
    def target_defer(d):
        next(g for g in d["challenge_groups"] if g["stage"] == "counter_argument")["target_option_ids"] = ["undecided"]

    with pytest.raises(topic_loader.TopicValidationError, match="只能包含立场选项"):
        load(target_defer)


def test_every_group_needs_both_intensities():
    def single(d):
        d["challenge_groups"][0]["variants"] = d["challenge_groups"][0]["variants"][:1]

    with pytest.raises(topic_loader.TopicValidationError, match="intensity"):
        load(single)


def test_bridge_is_verbatim_and_capped():
    out = load()
    assert any(g["bridge"] for g in out["challenge_groups"])

    def long_bridge(d):
        d["challenge_groups"][0]["bridge"] = "桥" * 151

    with pytest.raises(topic_loader.TopicValidationError, match="150"):
        load(long_bridge)


def test_e4_coverage_enforced_for_new_schema():
    def strip_condition(d):
        d["challenge_groups"] = [g for g in d["challenge_groups"] if g["stage"] != "condition_change"]

    with pytest.raises(topic_loader.TopicValidationError, match="condition_change"):
        load(strip_condition)


def test_defer_needs_two_clarifications():
    def strip_defer(d):
        d["challenge_groups"] = [
            g for g in d["challenge_groups"]
            if not (g["stage"] == "clarification" and "undecided" in g["target_option_ids"])
        ]

    with pytest.raises(topic_loader.TopicValidationError, match="undecided"):
        load(strip_defer)


def test_content_cannot_supply_undecided():
    def add_undecided(d):
        d["options"].append({"id": "undecided", "label": "暂不判断", "kind": "defer"})

    with pytest.raises(topic_loader.TopicValidationError, match="undecided"):
        load(add_undecided)


def test_requires_two_stance_options():
    def one(d):
        d["options"] = [d["options"][0]]

    with pytest.raises(topic_loader.TopicValidationError):
        load(one)


def test_sources_drop_verified_and_keep_metadata():
    def with_verified(d):
        d["sources"][0]["verified"] = True

    out = load(with_verified)
    assert "verified" not in out["sources"][0]
    assert {"publisher", "published_at", "language"} <= out["sources"][0].keys()
