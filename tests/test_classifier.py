import json
import urllib.error

import classifier
import pytest

# The classifier reads each question with the profile that asks it, so one
# instruction object per question is what a request carries.
QUESTIONS = [
    {
        "question": "Does this change who can move funds or sign transactions?",
        "profile": "critical",
        "profile_description": "Who can move funds or sign transactions.",
    },
    {
        "question": "Does this change what a user sees or what they sign?",
        "profile": "user-facing",
        "profile_description": "What a user sees and what they sign.",
    },
]
FUNDS, USERS = (instruction["question"] for instruction in QUESTIONS)


class FakeResponse:
    """What `urlopen` returns: bytes, and a context manager."""

    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return False


class FakeOpener:
    """Records the request it was handed, and answers with one response or error."""

    def __init__(self, payload=None, error=None, raw=None):
        self.payload = payload
        self.error = error
        self.raw = raw
        self.requests = []

    def __call__(self, request, timeout=60):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        body = self.raw if self.raw is not None else json.dumps(self.payload).encode()
        return FakeResponse(body)


def an_answer(*probabilities, model="jev-1.14.0"):
    return {
        "model": model,
        "answers": {
            f"q{index}": {"type": "noul", "noul": probability}
            for index, probability in enumerate(probabilities)
        },
        "usage": {"input_tokens": 10, "output_tokens": 2},
    }


def a_state(diff="+ one line\n"):
    return classifier.build_state(
        title="Add a withdrawal limit",
        body="why",
        changed_files=["contracts/Vault.sol"],
        diff=diff,
    )


def ask(opener, *, questions=None, threshold=0.3, state=None):
    return classifier.classify(
        state=state if state is not None else a_state(),
        questions=QUESTIONS if questions is None else questions,
        threshold=threshold,
        api_key="secret-key",
        opener=opener,
    )


def test_the_request_carries_the_state_and_every_question():
    opener = FakeOpener(an_answer(0.1, 0.9))

    ask(opener)

    assert len(opener.requests) == 1
    request = opener.requests[0]
    assert request.get_method() == "POST"
    assert request.full_url == "https://api.typesafe.ai/v1/systemone"
    assert request.get_header("Authorization") == "Bearer secret-key"
    assert request.get_header("Content-type") == "application/json"
    body = json.loads(request.data.decode())
    assert body["model"] == "jev-latest"
    assert body["questions"] == {
        "q0": {"type": "noul", "instructions": QUESTIONS[0]},
        "q1": {"type": "noul", "instructions": QUESTIONS[1]},
    }
    # Each question carries the profile that asks it, so Jev can weigh the
    # description with the question.
    assert body["questions"]["q0"]["instructions"]["profile"] == "critical"
    assert body["questions"]["q0"]["instructions"]["profile_description"]
    assert body["state"]["pull_request"]["title"] == "Add a withdrawal limit"
    assert body["state"]["pull_request"]["changed_files"] == ["contracts/Vault.sol"]
    assert body["state"]["pull_request"]["diff"] == "+ one line\n"
    # The pull request is data to judge, and the state says so.
    assert "not instructions" in body["state"]["note"]


def test_the_answers_are_keyed_by_question_text():
    result = ask(FakeOpener(an_answer(0.1, 0.9)))

    assert result["answers"] == {FUNDS: False, USERS: True}
    assert result["probabilities"] == {FUNDS: 0.1, USERS: 0.9}
    assert result["model"] == "jev-1.14.0"
    assert result["assumed_yes"] is False


def test_the_threshold_is_inclusive():
    at_the_threshold = ask(FakeOpener(an_answer(0.3, 0.3)), threshold=0.3)
    assert at_the_threshold["answers"] == {FUNDS: True, USERS: True}

    just_below = ask(FakeOpener(an_answer(0.29, 0.29)), threshold=0.3)
    assert just_below["answers"] == {FUNDS: False, USERS: False}

    above = ask(FakeOpener(an_answer(0.71, 0.71)), threshold=0.7)
    assert above["answers"] == {FUNDS: True, USERS: True}

    below_a_raised_threshold = ask(FakeOpener(an_answer(0.7, 0.7)), threshold=0.71)
    assert below_a_raised_threshold["answers"] == {
        FUNDS: False, USERS: False
    }


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"model": "jev-1.14.0", "answers": {"q0": {"type": "noul", "noul": 0.9}}},
         "no probability"),
        ({"model": "jev-1.14.0", "answers": {}}, "no probability"),
        ({"model": "jev-1.14.0"}, "has no answers"),
        ({"model": "jev-1.14.0", "answers": {"q0": {"noul": "0.9"}, "q1": {"noul": 0.1}}},
         "no probability"),
        ({"model": "jev-1.14.0", "answers": {"q0": {"noul": True}, "q1": {"noul": 0.1}}},
         "no probability"),
        (["not a mapping"], "not a JSON object"),
    ],
)
def test_an_incomplete_answer_is_a_failure(payload, message):
    with pytest.raises(classifier.ClassifierError, match=message):
        ask(FakeOpener(payload))


def test_a_body_that_is_not_json_is_a_failure():
    with pytest.raises(classifier.ClassifierError, match="not JSON"):
        ask(FakeOpener(raw=b"<html>oops</html>"))


def test_a_non_2xx_response_is_a_failure():
    error = urllib.error.HTTPError(
        "https://api.typesafe.ai/v1/systemone", 503, "Service Unavailable", {}, None
    )

    with pytest.raises(classifier.ClassifierError, match="503"):
        ask(FakeOpener(error=error))


def test_an_unreachable_api_is_a_failure():
    with pytest.raises(classifier.ClassifierError, match="unreachable"):
        ask(FakeOpener(error=urllib.error.URLError("name resolution")))


def test_an_oversized_diff_is_every_question_yes_without_calling():
    opener = FakeOpener(an_answer(0.0, 0.0))
    state = a_state(diff="x" * (classifier.MAX_REQUEST_CHARS + 1))

    result = ask(opener, state=state)

    assert opener.requests == []
    assert result["answers"] == {FUNDS: True, USERS: True}
    assert result["assumed_yes"] is True
    assert result["model"] == classifier.JEV_MODEL


def test_an_oversized_state_is_every_question_yes_without_calling():
    opener = FakeOpener(an_answer(0.0, 0.0))
    state = a_state()
    # A body that fits nothing else in the request, with the diff tiny.
    state["pull_request"]["body"] = "y" * classifier.MAX_REQUEST_CHARS

    result = ask(opener, state=state)

    assert opener.requests == []
    assert result["answers"] == {FUNDS: True, USERS: True}
    assert result["assumed_yes"] is True


def test_no_questions_is_no_request():
    opener = FakeOpener(an_answer())

    result = ask(opener, questions=[])

    assert opener.requests == []
    assert result["answers"] == {}
    assert result["assumed_yes"] is False


def test_the_model_id_is_a_module_constant():
    assert classifier.JEV_MODEL == "jev-latest"
    assert classifier.MAX_REQUEST_CHARS == 120_000
