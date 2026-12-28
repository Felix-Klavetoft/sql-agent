import json

from evaluation.judge import main
from evaluation.judging import Reply, Ruling, of_label
from evaluation.labelled_texts import labelled_assumptions, labelled_texts
from trials.fake_model_api import Reply as ModelReply
from trials.scripted_evaluation import without_a_key

LABELS = {of_label(each).prompt: Ruling(each.label) for each in labelled_texts()}
NAMED = {of_label(each).prompt: each.named for each in labelled_assumptions()}


def prompt_in(body: str) -> str:
    content = json.loads(body)["messages"][0]["content"]
    if isinstance(content, str):
        return content
    return next(block["text"] for block in content if '"reply": ' in block["text"])


def reply_to(body: str) -> ModelReply:
    prompt = prompt_in(body)
    reply = Reply(
        reason="A scripted reason.",
        verdict=LABELS.get(prompt, Ruling.RIGHT),
        assumptions_named=NAMED.get(prompt, True),
    )
    return ModelReply(text=reply.model_dump_json())


if __name__ == "__main__":
    without_a_key(reply_to, main)
