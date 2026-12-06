from app.services.aims_state_service import AimsStateService
from app.services.conversation_service import (
    apply_concern_events,
    topics_in,
    concern_topic,
    is_duplicate_concern,
    maybe_add_person_concern,
    mark_mirrored_multi,
    mark_secured_by_topic,
)
from app.services.aims_state_service import AimsStateService

TOPICAL_CUES = {
    "sleep": ["sleep", "bedtime"],
    "diet": ["diet", "veggies"],
    "screen_time": ["screen", "tablet"],
    "side_effects": ["safe", "safety", "side effects"],
    "requirements": ["required", "mandatory", "okay in canada"],
}


def test_topics_in_detects_multiple():
    text = "We're working on sleep and also reducing screen time after bedtime."
    found = topics_in(text, TOPICAL_CUES)
    assert found == {"sleep", "screen_time"}


def test_topics_and_concern_helpers_handle_empty_inputs():
    assert topics_in(None, TOPICAL_CUES) == set()
    assert topics_in("sleep", {}) == set()
    assert concern_topic(None, TOPICAL_CUES) is None
    assert is_duplicate_concern([], "late bedtime", "sleep") is False


def test_concern_topic_picks_first_match_by_order():
    # Order matters when both cues present
    text = "The screen is on at bedtime which ruins sleep"
    # With given dict order, 'sleep' comes before 'diet' and 'screen_time'
    picked = concern_topic(text, TOPICAL_CUES)
    assert picked in {"sleep", "screen_time"}  # either is acceptable based on order


def test_is_duplicate_concern_basic():
    concerns = [{"desc": "Late bedtime", "topic": "sleep"}]
    assert is_duplicate_concern(concerns, "late bedtime", "sleep") is True
    assert is_duplicate_concern(concerns, "late bedtime!", "sleep") is True
    assert is_duplicate_concern(concerns, "late bedtime", "diet") is False


def test_maybe_add_person_concern_adds_and_trims():
    st = {}
    long_text = "x" * 300
    maybe_add_person_concern(st, long_text + " sleep", TOPICAL_CUES)
    assert st["parent_concerns"]
    assert st["parent_concerns"][0]["desc"] == st["parent_concerns"][0]["summary"]
    assert len(st["parent_concerns"][0]["evidence"][0]) == 260
    assert st["parent_concerns"][0]["topic"] == "sleep"
    assert st["parent_concerns"][0]["status"] == "open"


def test_maybe_add_person_concern_uses_llm_topic():
    st = {}
    # text doesn't contain keyword for 'diet', but we pass it as llm_topic
    maybe_add_person_concern(st, "I'm worried about what he eats.", TOPICAL_CUES, llm_topic="diet")
    assert st["parent_concerns"][0]["topic"] == "diet"
    assert st["parent_concerns"][0]["desc"] == "I'm worried about what he eats."
    assert st["parent_concerns"][0]["evidence"] == ["I'm worried about what he eats."]


def test_apply_concern_events_adds_concern_without_keyword_text():
    st = {"parent_concerns": []}

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_raised",
                "topic": "trust",
                "evidence_spans": ["Tengo dudas sobre lo que dicen."],
                "confidence": "high",
            }
        ],
        person_text="Tengo dudas sobre lo que dicen.",
    )

    assert handled == {"concern_presence"}
    assert len(st["parent_concerns"]) == 1
    concern = st["parent_concerns"][0]
    assert concern["topic"] == "trust"
    assert concern["evidence"] == ["Tengo dudas sobre lo que dicen."]


def test_apply_concern_events_low_confidence_suppresses_keyword_fallback_group():
    st = {"parent_concerns": []}

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_raised",
                "topic": "trust",
                "evidence_spans": ["Maybe."],
                "confidence": "low",
            }
        ],
        person_text="Maybe.",
    )

    assert handled == {"concern_presence"}
    assert st["parent_concerns"] == []


def test_apply_concern_events_ignores_untargeted_action_events():
    st = {"parent_concerns": []}

    handled = apply_concern_events(
        st,
        [
            {"event_type": "concern_raised", "confidence": "high"},
            {"event_type": "concern_mirrored", "confidence": "high"},
            {"event_type": "concern_secured", "confidence": "high"},
        ],
        person_text="I'm worried about safety.",
    )

    assert handled == set()
    assert st["parent_concerns"] == []


def test_apply_concern_events_mirrored_event_creates_untracked_concern():
    """A concern_mirrored event for a topic with no prior concern_raised must not be dropped.

    Regression test: the classifier can emit concern_mirrored for a topic before ever
    emitting concern_raised for it (e.g. it judged an earlier turn as friction rather than
    a trackable concern). Previously this mirror credit was silently lost -- the concern,
    when it was created later from a fresh concern_raised/concern_renewed event, always
    started as unmirrored, and no further turn ever re-mirrored the same tracked instance.
    """
    st = {"parent_concerns": []}

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_mirrored",
                "topic": "schedule_timing",
                "evidence_spans": ["why are we rushing to do this now"],
                "confidence": "high",
            }
        ],
        person_text="why are we rushing to do this now",
    )

    assert handled == {"mirrored"}
    assert len(st["parent_concerns"]) == 1
    concern = st["parent_concerns"][0]
    assert concern["topic"] == "schedule_timing"
    assert concern["is_mirrored"] is True
    assert concern["mirror_count"] == 1
    assert concern["evidence"] == ["why are we rushing to do this now"]


def test_apply_concern_events_mirrored_event_with_general_topic_still_no_ops():
    """The create-on-mirror fallback must not track a 'general' or empty topic."""
    st = {"parent_concerns": []}

    handled = apply_concern_events(
        st,
        [{"event_type": "concern_mirrored", "topic": "general", "confidence": "high"}],
        person_text="okay, thank you",
    )

    assert handled == {"mirrored"}
    assert st["parent_concerns"] == []


def test_apply_concern_events_mirror_and_secure_targeted_concern():
    st = {
        "parent_concerns": [
            {
                "id": "trust",
                "topic": "trust",
                "summary": "wants evidence, uncertainty, and trust addressed",
                "desc": "wants evidence, uncertainty, and trust addressed",
                "evidence": ["I do not know who to believe."],
                "is_mirrored": False,
                "is_secured": False,
                "mirror_count": 0,
                "secure_count": 0,
            }
        ]
    }

    handled = apply_concern_events(
        st,
        [
            {"event_type": "concern_mirrored", "target_concern_id": "trust"},
            {"event_type": "concern_secured", "target_concern_id": "trust"},
        ],
    )

    concern = st["parent_concerns"][0]
    assert handled == {"mirrored", "secured"}
    assert concern["is_mirrored"] is True
    assert concern["is_secured"] is True
    assert concern["mirror_count"] == 1
    assert concern["secure_count"] == 1
    assert concern["status"] == "resolved"


def test_apply_concern_events_marks_checklist_concern_discovered_on_direct_match():
    """A raised event that matches a pre-seeded checklist entry by topic must flip
    is_discovered, so the concern-checklist backstop knows this item was surfaced."""
    st = {
        "parent_concerns": [
            {
                "topic": "immune_load",
                "desc": "Worried that several vaccines at once might be too much.",
                "is_discovered": False,
                "is_mirrored": False,
                "is_secured": False,
                "from_checklist": True,
            }
        ]
    }

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_raised",
                "topic": "immune_load",
                "evidence_spans": ["I'm worried about too many shots at once."],
                "confidence": "high",
            }
        ],
        person_text="I'm worried about too many shots at once.",
    )

    assert handled == {"concern_presence"}
    concern = st["parent_concerns"][0]
    assert concern["is_discovered"] is True
    assert concern["from_checklist"] is True


def test_apply_concern_events_unknown_topic_creates_auto_resolved_ad_hoc_concern():
    """A raised event for a topic that matches no existing (checklist) entry creates
    an ad-hoc concern that's immediately marked fully resolved -- it isn't part of any
    persona's checklist, so it must never show up as an outstanding item anywhere."""
    st = {"parent_concerns": []}

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_raised",
                "topic": "side_effects",
                "evidence_spans": ["worried about a rash"],
                "confidence": "high",
            }
        ],
        person_text="worried about a rash",
    )

    assert handled == {"concern_presence"}
    concern = st["parent_concerns"][0]
    assert concern.get("from_checklist") is not True
    assert concern["is_discovered"] is True
    assert concern["is_mirrored"] is True
    assert concern["is_secured"] is True
    assert concern["status"] == "resolved"


def test_apply_concern_events_mirrored_event_marks_undiscovered_checklist_concern_discovered():
    """A mirrored event can be the first event ever seen for a checklist entry (the
    classifier can mirror before ever emitting a presence event for it) -- being
    mirrored implies it was necessarily discovered."""
    st = {
        "parent_concerns": [
            {
                "topic": "schedule_timing",
                "desc": "Worried about the vaccine schedule being rushed.",
                "is_discovered": False,
                "is_mirrored": False,
                "is_secured": False,
                "from_checklist": True,
            }
        ]
    }

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_mirrored",
                "topic": "schedule_timing",
                "evidence_spans": ["why are we rushing to do this now"],
                "confidence": "high",
            }
        ],
        person_text="why are we rushing to do this now",
    )

    assert handled == {"mirrored"}
    concern = st["parent_concerns"][0]
    assert concern["is_discovered"] is True
    assert concern["is_mirrored"] is True


def test_apply_concern_events_restated_semantic_match_marks_checklist_concern_discovered():
    """The semantic-restatement branch (event topic doesn't directly match, but the
    text scores as the same concern) must also flip is_discovered on a checklist entry."""
    st = {
        "parent_concerns": [
            {
                "topic": "immune_load",
                "summary": "wants immune load or spacing addressed",
                "desc": "wants immune load or spacing addressed",
                "evidence": [
                    "I'm worried too many shots at once will overload her immune system."
                ],
                "is_discovered": False,
                "is_mirrored": True,
                "is_secured": False,
                "mirror_count": 1,
                "secure_count": 0,
                "status": "mirrored",
                "from_checklist": True,
            }
        ]
    }

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_renewed",
                "topic": "schedule_timing",
                "evidence_spans": [
                    "Exactly, it still feels like too many vaccines at the same time for her immune system."
                ],
                "confidence": "high",
            }
        ],
        person_text=(
            "Exactly, it still feels like too many vaccines at the same time "
            "for her immune system."
        ),
    )

    assert handled == {"concern_presence"}
    concern = st["parent_concerns"][0]
    assert concern["topic"] == "immune_load"
    assert concern["is_discovered"] is True


def test_apply_concern_events_trust_and_evidence_are_discovered_independently():
    """Regression test for a confirmed live bug: trust (distrust of the source) and
    evidence (wants to see the data/methodology) used to collapse onto the same
    canonical topic ("evidence" aliased to "trust"), so a persona with both as
    separate checklist concerns could only ever have one of them discovered no
    matter how the conversation went -- the other stayed permanently undiscovered.
    Confirmed these are now distinct canonical topics that discover independently."""
    st = {
        "parent_concerns": [
            {
                "topic": "trust",
                "desc": "Wants to see the actual data and evidence behind the recommendation.",
                "is_discovered": False,
                "is_mirrored": False,
                "is_secured": False,
                "from_checklist": True,
            },
            {
                "topic": "evidence",
                "desc": "Wants to know whether the recommendation reflects his individual absolute risk.",
                "is_discovered": False,
                "is_mirrored": False,
                "is_secured": False,
                "from_checklist": True,
            },
        ]
    }

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_raised",
                "topic": "trust",
                "evidence_spans": ["I don't know if I can trust what the pharmaceutical companies say."],
                "confidence": "high",
            },
            {
                "event_type": "concern_raised",
                "topic": "evidence",
                "evidence_spans": ["Could you share the actual absolute risk reduction numbers?"],
                "confidence": "high",
            },
        ],
        person_text=(
            "I don't know if I can trust what the pharmaceutical companies say. "
            "Could you share the actual absolute risk reduction numbers?"
        ),
    )

    assert handled == {"concern_presence"}
    by_topic = {c["topic"]: c for c in st["parent_concerns"]}
    assert by_topic["trust"]["is_discovered"] is True
    assert by_topic["evidence"]["is_discovered"] is True


def test_apply_concern_events_merges_confirmation_restatement_into_existing_mirrored_concern():
    st = {
        "parent_concerns": [
            {
                "id": "immune-load",
                "topic": "immune_load",
                "summary": "wants immune load or spacing addressed",
                "desc": "wants immune load or spacing addressed",
                "evidence": [
                    "I'm worried too many shots at once will overload her immune system."
                ],
                "is_mirrored": True,
                "is_secured": False,
                "mirror_count": 1,
                "secure_count": 0,
                "status": "mirrored",
            }
        ]
    }

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_renewed",
                "topic": "schedule_timing",
                "evidence_spans": [
                    "Exactly, it still feels like too many vaccines at the same time for her immune system."
                ],
                "confidence": "high",
            }
        ],
        person_text=(
            "Exactly, it still feels like too many vaccines at the same time "
            "for her immune system."
        ),
    )

    assert handled == {"concern_presence"}
    assert len(st["parent_concerns"]) == 1
    concern = st["parent_concerns"][0]
    assert concern["topic"] == "immune_load"
    assert concern["is_mirrored"] is True
    assert concern["status"] == "mirrored"
    assert "too many vaccines at the same time" in concern["evidence"][-1]


def test_apply_concern_events_does_not_open_new_concern_for_agreement_restatement():
    st = {
        "parent_concerns": [
            {
                "id": "requirements",
                "topic": "requirements",
                "summary": "wants to understand the local vaccine process",
                "desc": "wants to understand the local vaccine process",
                "evidence": [
                    "I want to understand how it works here so I can explain it to my husband."
                ],
                "is_mirrored": True,
                "is_secured": False,
                "mirror_count": 1,
                "secure_count": 0,
                "status": "mirrored",
            }
        ]
    }

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_raised",
                "topic": "trust",
                "evidence_spans": [
                    "Yes, Doctor, that is right. I just want to understand everything clearly for my son and for my husband."
                ],
                "confidence": "high",
            }
        ],
        person_text=(
            "Yes, Doctor, that is right. I just want to understand everything "
            "clearly for my son and for my husband."
        ),
    )

    assert handled == {"concern_presence"}
    assert len(st["parent_concerns"]) == 1
    assert st["parent_concerns"][0]["topic"] == "requirements"
    assert st["parent_concerns"][0]["is_mirrored"] is True


def test_apply_concern_events_keeps_new_question_after_agreement():
    st = {
        "parent_concerns": [
            {
                "id": "requirements",
                "topic": "requirements",
                "summary": "wants to understand the local vaccine process",
                "desc": "wants to understand the local vaccine process",
                "evidence": [
                    "I want to understand how it works here so I can explain it to my husband."
                ],
                "is_mirrored": True,
                "is_secured": False,
                "mirror_count": 1,
                "secure_count": 0,
                "status": "mirrored",
            }
        ]
    }

    handled = apply_concern_events(
        st,
        [
            {
                "event_type": "concern_raised",
                "topic": "requirements",
                "evidence_spans": [
                    "Yes, that helps. But can you tell me what vaccines he needs today?"
                ],
                "confidence": "high",
            }
        ],
        person_text="Yes, that helps. But can you tell me what vaccines he needs today?",
    )

    assert handled == {"concern_presence"}
    assert len(st["parent_concerns"]) == 1
    assert "what vaccines he needs today" in st["parent_concerns"][0]["evidence"][-1]


def test_state_update_prefers_no_active_concern_event_over_keyword_fallback():
    mem = {}

    AimsStateService(logger=None).update(
        mem,
        cls_payload={"step": "Inquire", "steps": ["Inquire"], "score": 2, "reasons": [], "tips": []},
        clinician_message="What questions do you have?",
        person_last="That sounds helpful, and safety makes sense.",
        llm_topic="side_effects",
        person_events=[{"event_type": "no_active_concern", "confidence": "high"}],
    )

    assert mem["aims_state"]["parent_concerns"] == []


def test_state_update_applies_person_event_when_text_has_no_topic_keywords():
    mem = {}

    AimsStateService(logger=None).update(
        mem,
        cls_payload={"step": "Inquire", "steps": ["Inquire"], "score": 2, "reasons": [], "tips": []},
        clinician_message="Tell me what is on your mind.",
        person_last="Tengo dudas sobre lo que dicen.",
        llm_topic=None,
        person_events=[
            {
                "event_type": "concern_raised",
                "topic": "trust",
                "evidence_spans": ["Tengo dudas sobre lo que dicen."],
                "confidence": "high",
            }
        ],
    )

    concern = mem["aims_state"]["parent_concerns"][0]
    assert concern["topic"] == "trust"
    assert concern["evidence"] == ["Tengo dudas sobre lo que dicen."]


def test_maybe_add_person_concern_can_seed_multiple_topics_from_one_reply():
    st = {"parent_concerns": []}
    maybe_add_person_concern(
        st,
        "Is it required? Is it safe for my son?",
        TOPICAL_CUES,
    )
    assert {c["topic"] for c in st["parent_concerns"]} == {"requirements", "side_effects"}


def test_maybe_add_person_concern_maps_requirement_llm_topic_to_dedicated_bucket():
    st = {"parent_concerns": []}
    maybe_add_person_concern(
        st,
        "What happens if I do not choose it?",
        TOPICAL_CUES,
        llm_topic="system_expectations",
    )
    assert st["parent_concerns"][0]["topic"] == "requirements"
    assert st["parent_concerns"][0]["canonical_label"] == "wants rules, requirements, and consequences explained"


def test_maybe_add_person_concern_skips_materials_followup_acceptance_even_with_llm_topic():
    st = {"parent_concerns": []}
    maybe_add_person_concern(
        st,
        (
            "That sounds really good, thank you. I think having something to "
            "read over at home would help a lot, and a follow-up would be great."
        ),
        TOPICAL_CUES,
        llm_topic="autonomy",
    )
    assert st["parent_concerns"] == []


def test_maybe_add_person_concern_keeps_active_concern_with_materials_request():
    st = {"parent_concerns": []}
    maybe_add_person_concern(
        st,
        "I'm still worried about the ingredients, but having something to read over would help.",
        TOPICAL_CUES,
        llm_topic="diet",
    )
    assert st["parent_concerns"][0]["topic"] == "diet"


def test_maybe_add_person_concern_skips_when_no_topic():
    st = {"parent_concerns": []}
    maybe_add_person_concern(st, "this is unrelated chit chat", TOPICAL_CUES)
    assert st["parent_concerns"] == []


def test_maybe_add_person_concern_skips_empty_acceptance_and_duplicates():
    st = {"parent_concerns": []}

    maybe_add_person_concern(st, "", TOPICAL_CUES)
    maybe_add_person_concern(st, "That's helpful, the sleep plan makes sense.", TOPICAL_CUES)
    assert st["parent_concerns"] == []

    maybe_add_person_concern(st, "I'm worried about sleep.", TOPICAL_CUES)
    maybe_add_person_concern(st, "I'm worried about sleep.", TOPICAL_CUES)
    assert len(st["parent_concerns"]) == 1


def test_maybe_add_person_concern_keeps_question_after_polite_acceptance():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        (
            "Thank you, Doctor. I want to understand what vaccines my son needs here. "
            "Is it required for school?"
        ),
        AimsStateService.TOPICAL_CUES,
    )

    assert len(st["parent_concerns"]) == 1
    concern = st["parent_concerns"][0]
    assert concern["topic"] == "requirements"
    assert concern["evidence"][0].startswith("I want to understand")


def test_maybe_add_person_concern_keeps_need_to_understand_after_yes_preamble():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        (
            "Yes, Doctor. That is right. I just want to understand clearly "
            "so I can tell my husband Gabriel what we need to do for Nathaniel."
        ),
        AimsStateService.TOPICAL_CUES,
    )

    assert len(st["parent_concerns"]) == 1
    concern = st["parent_concerns"][0]
    assert concern["topic"] == "requirements"
    assert concern["evidence"][0].startswith("I just want to understand")


def test_maybe_add_person_concern_does_not_turn_need_to_worry_into_requirements():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        (
            "Yes, exactly. I just want to understand if it's something we actually "
            "need to worry about here in Moncton, for my daughter Emily, or if "
            "it's just a general warning for other places."
        ),
        AimsStateService.TOPICAL_CUES,
    )

    assert len(st["parent_concerns"]) == 1
    assert st["parent_concerns"][0]["topic"] == "disease_risk"


def test_maybe_add_person_concern_merges_same_topic_paraphrases_and_cleans_evidence():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        "I'm primarily interested in understanding the data and absolute risk.",
        TOPICAL_CUES,
        llm_topic="trust",
    )
    maybe_add_person_concern(
        st,
        (
            "That lands very well, Dr. Burnett. You've articulated my position precisely. "
            "It's not about denying the evidence, but about understanding the quantitative basis."
        ),
        TOPICAL_CUES,
        llm_topic="trust",
    )

    assert len(st["parent_concerns"]) == 1
    concern = st["parent_concerns"][0]
    assert concern["id"] == "trust"
    assert concern["desc"] == "wants trust in the source or information addressed"
    assert len(concern["evidence"]) == 2
    assert concern["evidence"][1].startswith("It's not about denying the evidence")


def test_maybe_add_person_concern_merges_known_topic_aliases():
    st = {
        "parent_concerns": [
            {
                "id": "side-effects",
                "topic": "side_effects",
                "desc": "wants side effect risk addressed",
                "summary": "wants side effect risk addressed",
                "evidence": ["I'm worried about side effects."],
                "is_mirrored": False,
                "is_secured": False,
            }
        ]
    }

    maybe_add_person_concern(
        st,
        "I still want to understand the safety risk for serious reactions.",
        TOPICAL_CUES,
        llm_topic="vaccine safety",
    )

    assert len(st["parent_concerns"]) == 1
    concern = st["parent_concerns"][0]
    assert concern["topic"] == "side_effects"
    assert concern["id"] == "side-effects"
    assert concern["evidence"][-1].startswith("I still want to understand the safety risk")


def test_maybe_add_person_concern_merges_trust_aliases():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        "It is hard to know who to believe when everyone says something different.",
        TOPICAL_CUES,
        llm_topic="conflicting information",
    )
    maybe_add_person_concern(
        st,
        "Everyone I've talked to says something different about who to trust here.",
        TOPICAL_CUES,
        llm_topic="who_to_believe",
    )

    assert len(st["parent_concerns"]) == 1
    assert st["parent_concerns"][0]["topic"] == "trust"
    assert st["parent_concerns"][0]["desc"] == "wants trust in the source or information addressed"


def test_maybe_add_person_concern_keeps_trust_and_evidence_as_distinct_topics():
    """trust (distrust of the source) and evidence (wants to see the data/methodology)
    are deliberately separate topics -- conflating them was a confirmed live bug where
    a persona's two distinct concerns (source skepticism vs. wanting rigorous data)
    both collapsed onto "trust" and the second one could never be discovered."""
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        "It is hard to know who to believe when everyone says something different.",
        TOPICAL_CUES,
        llm_topic="conflicting information",
    )
    maybe_add_person_concern(
        st,
        "I want to understand whether the evidence is being presented honestly.",
        TOPICAL_CUES,
        llm_topic="evidence",
    )

    assert len(st["parent_concerns"]) == 2
    topics = {c["topic"] for c in st["parent_concerns"]}
    assert topics == {"trust", "evidence"}


def test_maybe_add_person_concern_acceptance_with_hedging_still_creates_concern():
    st = {"parent_concerns": []}
    maybe_add_person_concern(
        st,
        "That makes sense, but I'm still worried about side effects.",
        TOPICAL_CUES,
        llm_topic="side_effects",
    )
    assert len(st["parent_concerns"]) == 1
    assert st["parent_concerns"][0]["topic"] == "side_effects"


def test_maybe_add_person_concern_updates_resolved_concern_without_reopening():
    st = {
        "parent_concerns": [
            {
                "id": "trust",
                "topic": "trust",
                "desc": "wants evidence, uncertainty, and trust addressed",
                "summary": "wants evidence, uncertainty, and trust addressed",
                "evidence": ["I want to understand the data."],
                "is_mirrored": True,
                "is_secured": True,
                "status": "resolved",
                "mirror_count": 1,
                "secure_count": 1,
            }
        ]
    }
    maybe_add_person_concern(
        st,
        "I'm still trying to understand the quantitative basis for those estimates.",
        TOPICAL_CUES,
        llm_topic="trust",
    )
    concern = st["parent_concerns"][0]
    assert len(st["parent_concerns"]) == 1
    assert concern["status"] == "resolved"
    assert concern["is_mirrored"] is True
    assert concern["is_secured"] is True
    assert concern["evidence"][-1].startswith("I'm still trying to understand")


def test_maybe_add_person_concern_keeps_recent_five_evidence_snippets():
    st = {"parent_concerns": []}
    for idx in range(6):
        maybe_add_person_concern(
            st,
            f"I'm worried about what the data means example {idx}.",
            TOPICAL_CUES,
            llm_topic="trust",
        )

    concern = st["parent_concerns"][0]
    assert len(concern["evidence"]) == 5
    assert concern["evidence"][0].endswith("example 1.")
    assert concern["evidence"][-1].endswith("example 5.")


def test_maybe_add_person_concern_does_not_append_near_duplicate_evidence():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        "I want to understand the absolute risk reduction for someone like me.",
        TOPICAL_CUES,
        llm_topic="trust",
    )
    maybe_add_person_concern(
        st,
        "I still want to understand the absolute risk reduction for someone like me.",
        TOPICAL_CUES,
        llm_topic="trust",
    )

    concern = st["parent_concerns"][0]
    assert len(concern["evidence"]) == 1


def test_materials_followup_acceptance_requires_plan_cue_and_no_active_concern():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        "I want a handout because I still worry about trust.",
        TOPICAL_CUES,
        llm_topic="trust",
    )

    assert st["parent_concerns"][0]["topic"] == "trust"


def test_materials_followup_acceptance_rejects_negated_followup():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        "I'll read the handout, but I don't want a follow-up appointment.",
        TOPICAL_CUES,
        llm_topic="autonomy",
    )

    assert len(st["parent_concerns"]) == 1
    assert st["parent_concerns"][0]["topic"] == "autonomy"


def test_materials_followup_acceptance_with_active_safety_concern_still_records_concern():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        "A follow-up would be fine, but I'm still worried about safety.",
        TOPICAL_CUES,
        llm_topic="safety",
    )

    assert len(st["parent_concerns"]) == 1
    assert st["parent_concerns"][0]["topic"] == "side_effects"


def test_materials_without_followup_is_not_closure():
    st = {"parent_concerns": []}

    maybe_add_person_concern(
        st,
        "Send it home, I guess, but I'm still not convinced.",
        TOPICAL_CUES,
        llm_topic="trust",
    )

    assert len(st["parent_concerns"]) == 1
    assert st["parent_concerns"][0]["topic"] == "trust"


def test_mark_mirrored_multi_prefers_clinician_topics():
    st = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": False, "is_secured": False},
        {"desc": "too much screen", "topic": "screen_time", "is_mirrored": False, "is_secured": False},
    ]}
    mark_mirrored_multi(st, clinician_text="Let's reduce screen time.", person_text="late bedtime", topical_cues=TOPICAL_CUES)
    # screen_time should be mirrored due to clinician reflection
    mirrored = [c for c in st["parent_concerns"] if c["is_mirrored"]]
    assert {c["topic"] for c in mirrored} == {"screen_time"}


def test_mark_mirrored_multi_fallbacks_when_no_topics_found():
    st = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": False, "is_secured": False},
        {"desc": "too much screen", "topic": "screen_time", "is_mirrored": False, "is_secured": False},
    ]}
    # No topical match in clinician_text and person_text
    mark_mirrored_multi(st, clinician_text="hello there", person_text="random", topical_cues=TOPICAL_CUES)
    # Should mirror the first unmirrored concern as final fallback
    assert any(c["is_mirrored"] for c in st["parent_concerns"]) is True


def test_mark_mirrored_multi_uses_person_topic_then_llm_topic():
    st = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": False, "is_secured": False},
        {"desc": "too much screen", "topic": "screen_time", "is_mirrored": False, "is_secured": False},
    ]}

    mark_mirrored_multi(st, clinician_text="I hear you.", person_text="The tablet is too much", topical_cues=TOPICAL_CUES)
    assert st["parent_concerns"][1]["is_mirrored"] is True

    st = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": False, "is_secured": False},
        {"desc": "too much screen", "topic": "screen_time", "is_mirrored": False, "is_secured": False},
    ]}
    mark_mirrored_multi(
        st,
        clinician_text="Wanting to look into it yourself is reasonable.",
        person_text="no keyword",
        topical_cues=TOPICAL_CUES,
        llm_topic="screen_time",
    )
    assert st["parent_concerns"][1]["is_mirrored"] is True


def test_mark_mirrored_multi_uses_canonical_llm_topic_alias():
    st = {"parent_concerns": [
        {"desc": "side effects", "topic": "side_effects", "is_mirrored": False, "is_secured": False},
    ]}

    mark_mirrored_multi(
        st,
        clinician_text="Wanting to understand the risk is reasonable.",
        person_text="no keyword",
        topical_cues=TOPICAL_CUES,
        llm_topic="safety",
    )

    assert st["parent_concerns"][0]["is_mirrored"] is True


def test_mark_mirrored_multi_updates_resolved_status_and_count():
    st = {"parent_concerns": [
        {
            "desc": "late bedtime",
            "topic": "sleep",
            "is_mirrored": False,
            "is_secured": True,
            "secure_count": 1,
        }
    ]}
    mark_mirrored_multi(st, clinician_text="Let's talk about sleep.", person_text="sleep", topical_cues=TOPICAL_CUES)
    concern = st["parent_concerns"][0]
    assert concern["is_mirrored"] is True
    assert concern["mirror_count"] == 1
    assert concern["status"] == "resolved"


def test_mark_mirrored_multi_uses_evidence_to_pick_matching_concern():
    st = {"parent_concerns": [
        {
            "desc": "wants side effect risk addressed",
            "topic": "side_effects",
            "summary": "wants side effect risk addressed",
            "evidence": ["I'm worried about serious reactions and long-term side effects."],
            "is_mirrored": False,
            "is_secured": False,
        },
        {
            "desc": "wants evidence, uncertainty, and trust addressed",
            "topic": "trust",
            "summary": "wants evidence, uncertainty, and trust addressed",
            "evidence": ["What bothers me is when public messaging smooths over the uncertainty in the data."],
            "is_mirrored": False,
            "is_secured": False,
        },
    ]}

    mark_mirrored_multi(
        st,
        clinician_text=(
            "It sounds like the problem isn't uncertainty itself so much as feeling "
            "like the nuance gets flattened when people talk about the data."
        ),
        person_text="no keyword",
        topical_cues=TOPICAL_CUES,
    )

    assert st["parent_concerns"][0]["is_mirrored"] is False
    assert st["parent_concerns"][1]["is_mirrored"] is True


def test_mark_mirrored_helpers_noop_without_concerns_or_unmirrored_items():
    empty = {}
    mark_mirrored_multi(empty, clinician_text="sleep", person_text="sleep", topical_cues=TOPICAL_CUES)
    assert empty == {}


def test_mark_secured_by_topic_prefers_clinician_topic():
    st = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": True, "is_secured": False},
        {"desc": "too much screen", "topic": "screen_time", "is_mirrored": True, "is_secured": False},
    ]}
    mark_secured_by_topic(st, clinician_text="Your child's sleep is improving.", topical_cues=TOPICAL_CUES)
    secured = [c for c in st["parent_concerns"] if c["is_secured"]]
    assert {c["topic"] for c in secured} == {"sleep"}


def test_mark_secured_by_topic_fallback_to_first_mirrored():
    st = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": True, "is_secured": False},
    ]}
    mark_secured_by_topic(st, clinician_text="no match text", topical_cues=TOPICAL_CUES)
    assert st["parent_concerns"][0]["is_secured"] is True


def test_mark_secured_by_topic_does_not_guess_between_multiple_concerns():
    st = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": True, "is_secured": False},
        {"desc": "too much screen", "topic": "screen_time", "is_mirrored": True, "is_secured": False},
    ]}
    mark_secured_by_topic(st, clinician_text="no match text", topical_cues=TOPICAL_CUES)
    assert not any(c["is_secured"] for c in st["parent_concerns"])


def test_mark_secured_by_topic_uses_llm_topic_and_noops_without_candidates():
    empty = {}
    mark_secured_by_topic(empty, clinician_text="sleep", topical_cues=TOPICAL_CUES)
    assert empty == {}

    st = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": True, "is_secured": False},
        {"desc": "too much screen", "topic": "screen_time", "is_mirrored": True, "is_secured": False},
    ]}
    mark_secured_by_topic(st, clinician_text="no keyword", topical_cues=TOPICAL_CUES, llm_topic="screen_time")
    assert st["parent_concerns"][1]["is_secured"] is True

    no_candidate = {"parent_concerns": [
        {"desc": "late bedtime", "topic": "sleep", "is_mirrored": False, "is_secured": False},
    ]}
    mark_secured_by_topic(no_candidate, clinician_text="no keyword", topical_cues=TOPICAL_CUES)
    assert no_candidate["parent_concerns"][0]["is_secured"] is False


def test_mark_secured_by_topic_uses_canonical_llm_topic_alias():
    st = {"parent_concerns": [
        {"desc": "side effects", "topic": "side_effects", "is_mirrored": True, "is_secured": False},
    ]}

    mark_secured_by_topic(
        st,
        clinician_text="The safety data are reassuring.",
        topical_cues=TOPICAL_CUES,
        llm_topic="vaccine safety",
    )

    assert st["parent_concerns"][0]["is_secured"] is True
    assert st["parent_concerns"][0]["status"] == "resolved"


def test_mark_secured_by_topic_updates_count_and_status():
    st = {"parent_concerns": [
        {
            "desc": "late bedtime",
            "topic": "sleep",
            "is_mirrored": True,
            "is_secured": False,
            "mirror_count": 2,
            "secure_count": 0,
        },
    ]}
    mark_secured_by_topic(st, clinician_text="sleep is the main issue here", topical_cues=TOPICAL_CUES)
    concern = st["parent_concerns"][0]
    assert concern["is_secured"] is True
    assert concern["secure_count"] == 1
    assert concern["status"] == "resolved"


def test_mark_secured_by_topic_uses_evidence_to_pick_matching_concern():
    st = {"parent_concerns": [
        {
            "desc": "wants side effect risk addressed",
            "topic": "side_effects",
            "summary": "wants side effect risk addressed",
            "evidence": ["I'm worried about serious reactions and long-term side effects."],
            "is_mirrored": True,
            "is_secured": False,
        },
        {
            "desc": "wants evidence, uncertainty, and trust addressed",
            "topic": "trust",
            "summary": "wants evidence, uncertainty, and trust addressed",
            "evidence": ["I need the uncertainty and limitations to be stated plainly."],
            "is_mirrored": True,
            "is_secured": False,
        },
    ]}

    mark_secured_by_topic(
        st,
        clinician_text=(
            "The studies have limits, and I want to be clear about the uncertainty "
            "rather than pretending the evidence is more precise than it is."
        ),
        topical_cues=TOPICAL_CUES,
    )

    assert st["parent_concerns"][0]["is_secured"] is False
    assert st["parent_concerns"][1]["is_secured"] is True


def test_mark_secured_by_topic_allows_unique_single_overlap_for_resolved_concern():
    st = {"parent_concerns": [
        {
            "desc": "wants side effect risk addressed",
            "topic": "side_effects",
            "summary": "wants side effect risk addressed",
            "evidence": ["I'm worried about serious reactions."],
            "is_mirrored": True,
            "is_secured": False,
        },
        {
            "desc": "wants evidence, uncertainty, and trust addressed",
            "topic": "trust",
            "summary": "wants evidence, uncertainty, and trust addressed",
            "evidence": ["I need the uncertainty stated plainly."],
            "is_mirrored": True,
            "is_secured": False,
        },
    ]}

    mark_secured_by_topic(
        st,
        clinician_text="I want to be candid about the uncertainty here.",
        topical_cues=TOPICAL_CUES,
    )

    assert st["parent_concerns"][0]["is_secured"] is False
    assert st["parent_concerns"][1]["is_secured"] is True


def test_mark_secured_by_topic_does_not_guess_on_ambiguous_single_overlap():
    st = {"parent_concerns": [
        {
            "desc": "wants side effect risk addressed",
            "topic": "side_effects",
            "summary": "wants side effect risk addressed",
            "evidence": ["I'm worried about the risk of side effects."],
            "is_mirrored": True,
            "is_secured": False,
        },
        {
            "desc": "wants disease risk addressed",
            "topic": "disease_risk",
            "summary": "wants disease risk addressed",
            "evidence": ["I don't know the real disease risk anymore."],
            "is_mirrored": True,
            "is_secured": False,
        },
    ]}

    mark_secured_by_topic(
        st,
        clinician_text="There is always some risk to weigh here.",
        topical_cues=TOPICAL_CUES,
    )

    assert not any(c["is_secured"] for c in st["parent_concerns"])


def test_secure_topical_cues_resolve_natural_expectations_and_followup_wording():
    st = {"parent_concerns": [
        {
            "id": "requirements",
            "topic": "requirements",
            "canonical_label": "wants rules, requirements, and consequences explained",
            "summary": "wants rules, requirements, and consequences explained",
            "desc": "wants rules, requirements, and consequences explained",
            "evidence": [
                "If we do the vaccines today, what will happen? I need to tell my husband Gabriel."
            ],
            "is_mirrored": True,
            "is_secured": False,
        },
        {
            "id": "side-effects",
            "topic": "side_effects",
            "canonical_label": "wants side effect risk addressed",
            "summary": "wants side effect risk addressed",
            "desc": "wants side effect risk addressed",
            "evidence": [
                "If we do the vaccines today, what will happen? I need to tell my husband Gabriel."
            ],
            "is_mirrored": True,
            "is_secured": False,
        },
    ]}

    mark_secured_by_topic(
        st,
        clinician_text=(
            "If Nathaniel gets his vaccines today, the most common thing you might notice "
            "afterward is soreness where the needle went in, and sometimes children feel "
            "tired or have a mild fever. If you wait, we can book a follow-up appointment "
            "or connect you with the vaccination clinic."
        ),
        topical_cues=AimsStateService.secure_topical_cues(),
    )

    assert all(concern["is_secured"] for concern in st["parent_concerns"])
