"""Present a short practice quiz on the desktop and grade definite answers locally."""

import unicodedata

from core import outcome
from core.intelligence.tools import validate


def _normalize(answer: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", answer).casefold().split())


def _grade(question: dict, given: str) -> bool | None:
    if question["options"]:
        return given == question["answer"]
    if _normalize(given) == _normalize(question["answer"]):
        return True
    return None  # Free responses can be equivalent without wording matching.


def study_quiz(parameters, player=None) -> str:
    validate(parameters, TOOL["parameters"])
    show_quiz = getattr(player, "show_quiz", None)
    if not callable(show_quiz):
        return outcome.failed("study_quiz", "The quiz board is available in the desktop app.")

    topic = parameters["topic"].strip()
    if not topic:
        raise ValueError("A study topic is required.")
    questions = []
    for question in parameters["questions"]:
        prompt, answer = (question[key].strip() for key in ("question", "answer"))
        options = [option.strip() for option in question.get("options", [])]
        if not prompt or not answer:
            raise ValueError("Each question needs a prompt and an answer.")
        if options and (len(options) < 2 or not all(options) or answer not in options
                        or len({_normalize(option) for option in options}) != len(options)):
            raise ValueError("Each multiple-choice question needs distinct options and a matching answer.")
        questions.append({"question": prompt, "answer": answer, "options": options,
                          "type": "multiple choice" if options else "free response",
                          "note": question.get("explanation", "").strip()})

    show_quiz(topic, questions, _grade)
    return outcome.started("study_quiz", questions=len(questions), phase="waiting_for_answers")


TOOL = {
    "name": "study_quiz",
    "description": "Open 1–5 practice questions in the desktop quiz board when the user asks to be tested. Use the established topic and skill level. Use options for multiple choice or omit them for free response. The board returns answers to this conversation on Finish.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "topic": {"type": "STRING", "minLength": 1, "maxLength": 120},
            "questions": {
                "type": "ARRAY", "minItems": 1, "maxItems": 5,
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "question": {"type": "STRING", "minLength": 1, "maxLength": 500},
                        "answer": {"type": "STRING", "minLength": 1, "maxLength": 300},
                        "options": {"type": "ARRAY", "maxItems": 5,
                                    "items": {"type": "STRING", "minLength": 1, "maxLength": 180}},
                        "explanation": {"type": "STRING", "maxLength": 400},
                    },
                    "required": ["question", "answer"],
                },
            },
        },
        "required": ["topic", "questions"],
    },
    "handler": study_quiz,
}
