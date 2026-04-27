from app.prompts.aims import (
    build_classify_turn_prompt as _build_classify_turn,
)
from app.prompts.aims import (
    build_endgame_detector_prompt as _build_endgame,
)
from app.prompts.aims import (
    get_classify_system_instruction as _get_classify_sysinstruction,
)


class AimsPromptBuilder:
    """Builds prompts and supporting context strings for AIMS coaching flows.

    This class composes existing pure helpers to avoid behavior drift while
    grouping responsibilities for easier unit testing.
    """

    @staticmethod
    def get_classify_system_instruction() -> str:
        """Return the static AIMS system instruction (cached, identical across requests)."""
        return _get_classify_sysinstruction()

    @staticmethod
    def build_classify_turn_prompt(
        *,
        person_last: str,
        clinician_last: str,
        prior_announced: bool,
        prior_phase: str,
        recent_context: str = "",
        inquired_concerns_list: list[str] = None,
        mirrored_concerns_list: list[str] = None,
        checklist_context: str | None = None,
    ) -> str:
        """Render the lean per-turn classification prompt (dynamic content only)."""
        return _build_classify_turn(
            person_last=person_last,
            clinician_last=clinician_last,
            prior_announced=prior_announced,
            prior_phase=prior_phase,
            recent_context=recent_context,
            inquired_concerns_list=inquired_concerns_list,
            mirrored_concerns_list=mirrored_concerns_list,
            checklist_context=checklist_context,
        )

    @staticmethod
    def build_endgame_detector_prompt(
        *,
        history_text: str,
        announced: bool,
        inquired_concerns: list[str],
        mirrored_concerns: list[str],
        secured_concerns: list[str],
    ) -> str:
        """Render endgame detector prompt."""
        return _build_endgame(
            history_text=history_text,
            announced=announced,
            inquired_concerns=inquired_concerns,
            mirrored_concerns=mirrored_concerns,
            secured_concerns=secured_concerns,
        )

    @staticmethod
    def build_unified_classify_prompt(
        *,
        mapping_markers_text: str,
        recent_ctx: str,
        parent_recent_concerns: list[str],
        parent_last: str,
        clinician_last: str,
        prior_announced: bool,
        prior_phase: str,
        context_turns: int,
        safety_hints: list[str],
    ) -> str:
        """Render unified classify prompt via external template.

        Combines AIMS, small talk, relevance, and safety.
        """
        from app.prompts.aims import build_unified_classify_prompt as _build

        return _build(
            mapping_markers_text=mapping_markers_text,
            recent_ctx=recent_ctx,
            parent_recent_concerns=parent_recent_concerns,
            parent_last=parent_last,
            clinician_last=clinician_last,
            prior_announced=prior_announced,
            prior_phase=prior_phase,
            context_turns=context_turns,
            safety_hints=safety_hints,
        )
