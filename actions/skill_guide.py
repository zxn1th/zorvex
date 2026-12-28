"""On-demand procedures for voice sessions with a fixed declaration set."""
from core import outcome
from core.intelligence.skills import SKILLS, select


def skill_guide(parameters):
    query = parameters["topic"].strip()
    matches = [s for s in SKILLS if s.title.casefold() == query.casefold()] or select(query)
    if not matches:
        return outcome.done("skill_guide", available=len(SKILLS)) + "\n" + ", ".join(s.title for s in SKILLS)
    return outcome.done("skill_guide", matched=len(matches)) + "\n" + "\n".join(
        f"{s.title}. {s.procedure} Candidate tools if declared here: {s.tools}." for s in matches)


TOOL = {
    "name": "skill_guide",
    "description": "Look up a local work procedure by topic, or use 'list' for the index. Guidance only. Use only tools declared for this session.",
    "parameters": {"type": "OBJECT", "properties": {"topic": {"type": "STRING", "minLength": 1, "maxLength": 240}},
                   "required": ["topic"]},
    "handler": skill_guide,
}
