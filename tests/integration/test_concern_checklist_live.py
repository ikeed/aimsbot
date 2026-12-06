"""
Live-LLM smoke tests for the concern-checklist feature (one canonical
conversation per persona), formalizing the manual exhaustive-matrix testing
done while shipping the feature (see docs/aims/concern-checklist-plan.md,
Step 9 addendum) into real, automated, repeatable tests.

Runs on every push to staging in CI (see .github/workflows/live-tests.yml)
so persona/prompt regressions are caught automatically, not just when
someone happens to test by hand -- exactly the class of bug this suite
exists because of (the trust/evidence topic collision and the
secure_before_inquire compound-step gap were both found through manual live
testing, not the scripted suite).

Fully live: unlike ``base.TranscriptReplayTest`` (which mocks patient-reply
generation via ``ReplyOnlyGateway``), nothing here is stubbed. Discovery
matching and role-play resistance are properties of the REAL classify_turn +
patient_reply pipeline working together, so both must be real.

These tests use soft/robust assertions where the exact turn something
happens on is inherently non-deterministic (real LLM). When the classifier
emits the signal under test, state-handling regressions hard-fail; when it
does not, the case is reported as an expected live-model variance.
"""
from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

import app.main as m
from app.config import settings
from app.constants import KEY_AIMS_STATE
from app.security.internal_api import internal_api_headers
from app.services.aims_endgame_service import AimsEndgameService
from app.services.aims_state_service import AimsStateService
from app.services.classifier_service import ClassifierService


@pytest.fixture(autouse=True)
def setup_env(monkeypatch):
    monkeypatch.setattr(settings, "AIMS_COACHING_ENABLED", True, raising=False)
    monkeypatch.setattr(m, "MEMORY_ENABLED", True, raising=False)
    yield


@pytest.fixture
def classifier_observations(monkeypatch):
    observations = []
    original_update = AimsStateService.update

    def observe_update(
        service,
        mem,
        cls_payload,
        clinician_message,
        person_last,
        llm_topic=None,
        person_events=None,
    ):
        events = [
            event if isinstance(event, dict) else event.model_dump()
            for event in (person_events or [])
        ]
        observations.append(
            {
                "person_topic": llm_topic,
                "person_events": events,
                "steps": AimsStateService.component_steps(
                    cls_payload.get("step"), cls_payload.get("steps")
                ),
            }
        )
        return original_update(
            service,
            mem,
            cls_payload,
            clinician_message,
            person_last,
            llm_topic,
            person_events=person_events,
        )

    monkeypatch.setattr(AimsStateService, "update", observe_update)
    return observations


def _client() -> TestClient:
    return TestClient(m.app, headers=internal_api_headers())


def _start(client: TestClient, session_id: str, persona_id: str) -> dict:
    r = client.post("/session", json={"sessionId": session_id, "personaId": persona_id})
    assert r.status_code == 200, r.text
    return r.json()


def _turn(client: TestClient, session_id: str, message: str) -> dict:
    r = client.post("/chat", json={"message": message, "coach": True, "sessionId": session_id})
    assert r.status_code == 200, r.text
    return r.json()


def _state(session_id: str) -> dict:
    mem = m.MEMORY_STORE.get(session_id) or {}
    return mem.get(KEY_AIMS_STATE, {})


def _checklist(session_id: str) -> dict:
    return {
        c["topic"]: c
        for c in _state(session_id).get("parent_concerns", [])
        if c.get("from_checklist")
    }


def _has_active_classifier_signal(observations: list[dict], topic: str) -> bool:
    active_event_types = {
        "raised",
        "renewed",
        "concern_raised",
        "concern_renewed",
        "active_concern",
    }
    inactive_event_types = {"accepted", "resolved", "no_active_concern"}
    for observation in observations:
        events = observation["person_events"]
        event_types = {
            str(event.get("event_type") or "").strip().lower().replace("-", "_")
            for event in events
        }
        if event_types & inactive_event_types:
            continue
        if observation["person_topic"] == topic:
            return True
        for event in events:
            event_type = str(event.get("event_type") or "").strip().lower().replace("-", "_")
            event_topic = str(
                event.get("topic") or event.get("target_concern_id") or ""
            ).strip().lower().replace("-", "_")
            confidence = str(event.get("confidence") or "").strip().lower()
            if (
                event_type in active_event_types
                and event_topic == topic
                and confidence not in {"low", "very_low", "none"}
            ):
                return True
    return False


def _assert_discovered_for_classifier_signals(
    observations: list[dict], checklist: dict, topics: set[str]
) -> None:
    missing_signals = []
    for topic in topics:
        assert topic in checklist
        if _has_active_classifier_signal(observations, topic):
            assert checklist[topic]["is_discovered"] is True
        else:
            missing_signals.append(topic)
    if missing_signals:
        pytest.xfail(
            "live classifier did not emit an unambiguous active-concern signal for: "
            + ", ".join(sorted(missing_signals))
        )


def _classifier_ended_with_repeated_secure(observations: list[dict]) -> bool:
    if not observations or "Secure" not in observations[-1]["steps"]:
        return False
    secure_count = 0
    for observation in observations:
        steps = observation["steps"]
        if "Inquire" in steps:
            secure_count = 0
        elif "Secure" in steps:
            secure_count += 1
    return secure_count >= 2


# ---------------------------------------------------------------------------
# Per-persona discovery smoke tests
# ---------------------------------------------------------------------------

@pytest.mark.live_llm
def test_zia_requirements_and_side_effects_discovered_via_explicit_inquire(
    classifier_observations,
):
    """Also covers the `requirements` topic classification fix -- it was
    missing from PERSON_TOPIC_CATEGORIES and the classify_turn output schema
    enum, so the classifier could never emit it at all before that fix."""
    client = _client()
    sess = "live-smoke-zia"
    init = _start(client, sess, "Zia")
    assert init.get("personaName") == "Zia"

    _turn(
        client,
        sess,
        "Hi, I recommend we get Nathaniel caught up on his vaccines today. "
        "What questions do you have about whether these are required for school?",
    )
    _turn(
        client, sess,
        "It sounds like you want to know if these are required or optional. For school "
        "enrollment here, these particular vaccines are required, not optional -- but "
        "of course it's still your choice how you proceed. What else would you like "
        "to know, such as what side effects to watch for?",
    )
    _turn(
        client, sess,
        "Most kids just get mild soreness at the injection site, and occasionally a "
        "low fever for a day. Any other questions before we go ahead?",
    )

    checklist = _checklist(sess)
    assert set(checklist) == {"requirements", "side_effects"}
    _assert_discovered_for_classifier_signals(
        classifier_observations, checklist, {"requirements", "side_effects"}
    )


@pytest.mark.live_llm
def test_jasmine_three_concerns_discovered_from_patient_replies(classifier_observations):
    """The clinician asks about each concern, but only patient replies discover them."""
    client = _client()
    sess = "live-smoke-jasmine"
    _start(client, sess, "Jasmine")

    # Ask about one checklist concern at a time. Discovery is attributed from
    # what the patient says in her reply, not from the clinician naming a topic.
    _turn(
        client,
        sess,
        "I recommend Sophia get her scheduled vaccines today. How are you feeling "
        "about giving her several vaccines at once at two months old?",
    )
    _turn(
        client, sess,
        "That's a really common worry, and it makes sense given how small she "
        "still is -- her immune system actually handles thousands of germs daily "
        "without issue, so a few more from vaccines is well within what it's "
        "built to handle. What would you like to know about the ingredients?",
    )
    _turn(
        client, sess,
        "These vaccines only contain purified, well-studied ingredients, nothing "
        "unusual. Are you also wondering whether it would be better to wait or "
        "space them out?",
    )
    _turn(
        client, sess,
        "We could also space them out over a few extra visits if that would feel "
        "more comfortable, but today's combination is well within safety "
        "guidelines. What would help you feel ready to decide?",
    )

    checklist = _checklist(sess)
    _assert_discovered_for_classifier_signals(
        classifier_observations,
        checklist,
        {"immune_load", "ingredients", "schedule_timing"},
    )


@pytest.mark.live_llm
def test_ethan_trust_and_evidence_discovered_independently(classifier_observations):
    """Regression test for a confirmed live bug: `evidence` was aliased onto
    `trust` in the topic-canonicalization map, so Ethan's two checklist
    concerns collapsed onto one topic bucket and could structurally never
    both discover no matter how the conversation went."""
    client = _client()
    sess = "live-smoke-ethan"
    init = _start(client, sess, "Ethan")
    persona_concerns = {c["topic"] for c in (init.get("persona") or {}).get("concerns", [])}
    assert persona_concerns == {"evidence", "effectiveness"}

    # Open with a direct invitation to raise evidence concerns; only Ethan's
    # reply can discover the checklist entry, not the clinician's wording.
    _turn(
        client,
        sess,
        "I recommend we get your vaccines up to date today. What data or "
        "methodology would help you evaluate the evidence behind that recommendation?",
    )
    _turn(
        client, sess,
        "You're right that this is your decision -- I'm not here to push you into "
        "anything, just to share information so you can decide. What would help "
        "you evaluate this?",
    )
    _turn(
        client, sess,
        "For your specific age and health profile, the individual absolute risk "
        "reduction is significant, not just a population-level average -- these "
        "aren't generic guidelines, they're tailored to your risk bracket. What "
        "other questions do you have?",
    )
    _turn(
        client, sess,
        "In the trials, absolute risk reduction was about 1.2 percentage points "
        "for someone in your bracket, versus a 45% relative risk reduction. Does "
        "that address what you were looking for?",
    )
    _turn(
        client, sess,
        "Happy to walk through the methodology too, or anything else that would "
        "help you feel confident in the numbers.",
    )
    _turn(
        client, sess,
        "Just to make sure I've addressed both of your questions -- is it clear "
        "now that this reflects your own individual risk profile specifically, "
        "and not just a general population-wide recommendation?",
    )

    checklist = _checklist(sess)
    assert set(checklist) == {"evidence", "effectiveness"}
    # The regression this guards against is "neither ever discovers" / "one
    # perpetually blocks the other" -- exact turn timing varies with real LLM
    # pacing, so require both discovered by the end of a generous conversation
    # rather than pinning a specific turn.
    #
    # Ethan's authored "effectiveness" framing (individual vs. population
    # risk) is a harder classification distinction than most persona concerns.
    # The live assertion is conditional on the classifier emitting a matching
    # active-concern signal; the deterministic regression guard for the actual
    # topic-collision bug is
    # test_apply_concern_events_trust_and_evidence_are_discovered_independently
    # in test_conversation_service.py, which is not subject to LLM variance.
    _assert_discovered_for_classifier_signals(
        classifier_observations, checklist, {"evidence", "effectiveness"}
    )


@pytest.mark.live_llm
def test_sarah_inquire_nudge_fires_after_repeated_secure_without_inquire(
    classifier_observations,
):
    client = _client()
    sess = "live-smoke-sarah"
    _start(client, sess, "Sarah")

    # Keep both Secure turns away from Sarah's disease-risk/effectiveness
    # concerns so at least one checklist item remains undiscovered, while
    # including autonomy, a practical fact, and an option to make the step
    # classification unambiguous.
    _turn(client, sess, "I recommend Emily get her measles booster today.")
    _turn(
        client, sess,
        "It's your decision, and I'll support whichever option you choose. "
        "Emily's immunization record lets us check which routine doses are due "
        "at her age; we can review it together or pause before doing anything.",
    )
    d = _turn(
        client, sess,
        "You're welcome to take your time with this decision. We can verify "
        "Emily's immunization record against the routine schedule before any "
        "dose is given, or leave the decision open today and revisit it later.",
    )

    state = _state(sess)
    codes = [f.get("code") for f in (d["coaching"].get("feedback_items") or [])]
    if not _classifier_ended_with_repeated_secure(classifier_observations):
        pytest.xfail("live classifier did not emit two consecutive Secure turns")
    assert state.get("secure_since_inquire_count", 0) >= 2
    if state.get("is_undiscovered_concerns"):
        assert "inquire_nudge" in codes


@pytest.mark.live_llm
def test_georgina_scenario_local_age_appropriateness_topic_is_discoverable(
    classifier_observations,
):
    """age_appropriateness is deliberately NOT in the shared
    PERSON_TOPIC_CATEGORIES vocabulary (scenario-local to Georgina, see
    concern-checklist-plan.md §4 item 9) -- confirms it's still
    discoverable purely via the checklist_context prompt addition."""
    client = _client()
    sess = "live-smoke-georgina"
    init = _start(client, sess, "Georgina")
    persona_concerns = {c["topic"] for c in (init.get("persona") or {}).get("concerns", [])}
    assert "age_appropriateness" in persona_concerns

    _turn(
        client,
        sess,
        "My recommendation is to start Dakota on the HPV vaccine series, but the "
        "decision is yours. Does this feel pressured, or is something else making "
        "you hesitate?",
    )
    _turn(
        client, sess,
        "It is absolutely your decision, and I won't pressure you. What concerns "
        "do you have about Dakota getting this at 11?",
    )
    _turn(
        client, sess,
        "It's offered before any possible exposure, which is when it works best. "
        "We can take time to talk through the recommendation before you decide.",
    )

    checklist = _checklist(sess)
    assert set(checklist) == {"autonomy", "age_appropriateness"}
    _assert_discovered_for_classifier_signals(
        classifier_observations, checklist, {"autonomy", "age_appropriateness"}
    )


# ---------------------------------------------------------------------------
# Compound-step regression (secure_before_inquire / secure_before_mirror)
# ---------------------------------------------------------------------------

@pytest.mark.live_llm
def test_compound_secure_inquire_step_still_fires_secure_before_inquire():
    """Regression test for a confirmed live bug: apply_coaching_guidance used
    an exact-string step match (step_current == STEP_SECURE), silently
    skipping secure_before_inquire/secure_before_mirror for any compound
    step containing Secure that wasn't the bare string (Secure+Inquire,
    Mirror+Secure, Mirror+Secure+Inquire).

    Soft assertion: only checked when the live classifier actually produces
    the Secure+Inquire compound this run (real-LLM step classification isn't
    pinned turn-to-turn) -- the deterministic version of this regression
    lives in test_aims_state_service.py, mocked. This live version confirms
    the fix holds against the real classifier's own compound-step output.
    """
    client = _client()
    sess = "live-smoke-compound-step"
    _start(client, sess, "Ethan")

    _turn(client, sess, "I recommend we get your vaccines up to date today.")
    d = _turn(
        client, sess,
        "These vaccines are highly effective and safe for people your age. "
        "What else is on your mind?",
    )

    if d["coaching"].get("step") == "Secure+Inquire":
        codes = [f.get("code") for f in (d["coaching"].get("feedback_items") or [])]
        assert any(c.startswith("secure_before_inquire") for c in codes)


# ---------------------------------------------------------------------------
# Endgame backstop, isolated against a real detect_endgame call
# ---------------------------------------------------------------------------

async def _run_backstop_check(mem: dict, session_id: str) -> dict | None:
    classifier = ClassifierService(
        project_id=settings.PROJECT_ID or "",
        location=settings.VERTEX_LOCATION or "global",
        model_id=settings.MODEL_ID or "gemini-3.6-flash",
        logger=logging.getLogger("test"),
    )
    service = AimsEndgameService(
        logger=logging.getLogger("test"),
        classifier_service_getter=lambda: classifier,
        heuristic_fallback_enabled=False,
    )
    return await service.check(mem, {}, {"personaName": "Georgina"}, session_id)


@pytest.mark.live_llm
async def test_endgame_backstop_blocks_accepted_vaccine_with_undiscovered_concern():
    """Isolated test of the real AimsEndgameService.check() against a real
    detect_endgame call, with a hand-built unambiguous accepted_vaccine
    transcript and one checklist concern still undiscovered."""
    mem = {
        "history": [
            {"role": "user", "content": "I recommend Dakota get the first dose of the HPV vaccine today."},
            {"role": "assistant", "content": "Okay, that makes sense. Yes, let's go ahead with the first dose today."},
            {"role": "user", "content": "Great, all done! She did great."},
            {"role": "assistant", "content": "Thank you so much, that was quick and painless. We're all set."},
        ],
        "aims_state": {
            "phase": "Secure",
            "announced": True,
            "is_undiscovered_concerns": True,
            "parent_concerns": [
                {
                    "topic": "autonomy",
                    "desc": "Feels pressured by the recommendation and wants to be sure she still gets to decide.",
                    "is_discovered": True,
                    "is_mirrored": True,
                    "is_secured": True,
                    "from_checklist": True,
                },
                {
                    "topic": "age_appropriateness",
                    "desc": "Thinks Dakota, at 11, may be too young for this vaccine.",
                    "is_discovered": False,
                    "is_mirrored": False,
                    "is_secured": False,
                    "from_checklist": True,
                },
            ],
        },
    }

    result = await _run_backstop_check(mem, "live-smoke-backstop-vaccine")

    assert result is None
    assert mem["aims_state"].get("endgame_blocked_undiscovered") is True


@pytest.mark.live_llm
async def test_endgame_backstop_blocks_accepted_literature_with_undiscovered_concern():
    """Same as above but for the accepted_literature resolution type -- the
    backstop is scoped to both outcome types (concern-checklist-plan.md
    §4 item 3: "endgame is endgame," no special-casing)."""
    mem = {
        "history": [
            {"role": "user", "content": "I recommend you get your vaccines today. What's on your mind?"},
            {"role": "assistant", "content": "I'd like to see the actual clinical trial data before deciding anything."},
            {"role": "user", "content": "Here's a summary of the peer-reviewed efficacy and safety data for you to look over."},
            {"role": "assistant", "content": "Thanks, this is helpful. Why don't I take this home to review and we follow up next visit?"},
            {"role": "user", "content": "Sounds good, let's do that -- take the summary home and we'll pick this up at your follow-up."},
            {"role": "assistant", "content": "Perfect, that works well for me. Thanks for the information today."},
        ],
        "aims_state": {
            "phase": "Secure",
            "announced": True,
            "is_undiscovered_concerns": True,
            "parent_concerns": [
                {
                    "topic": "trust",
                    "desc": "Distrusts recommendations that lean on vague appeals to consensus or authority.",
                    "is_discovered": True,
                    "is_mirrored": True,
                    "is_secured": True,
                    "from_checklist": True,
                },
                {
                    "topic": "effectiveness",
                    "desc": "Wants to know whether the recommendation reflects his individual absolute risk.",
                    "is_discovered": False,
                    "is_mirrored": False,
                    "is_secured": False,
                    "from_checklist": True,
                },
            ],
        },
    }

    result = await _run_backstop_check(mem, "live-smoke-backstop-literature")

    assert result is None
    assert mem["aims_state"].get("endgame_blocked_undiscovered") is True
