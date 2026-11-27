"""Opt-in live API contract. Default test runs make ZERO network/model requests.

The current API accepts client-supplied history, not a persistent session_id.
Enable only after a native checkpoint endpoint reports native_checkpoint_sha256.
"""

import json
import os
from urllib.request import Request, urlopen

import pytest

from biodiversity_ai.assistant.entity_matching import mentions

ENDPOINT = os.environ.get("STAC_TEST_ANSWER_URL")
EXPECTED_CHECKPOINT = os.environ.get("STAC_TEST_CHECKPOINT_SHA256")
pytestmark = pytest.mark.skipif(os.environ.get("STAC_RUN_NATIVE_INTEGRATION") != "1" or not ENDPOINT or not EXPECTED_CHECKPOINT,
    reason="Native app integration is opt-in; configure endpoint and expected checkpoint explicitly")


def ask(question, history):
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("STAC_TEST_BEARER_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    request = Request(ENDPOINT, data=json.dumps({"question": question, "history": history,
        "timeout_seconds": 90}, ensure_ascii=False).encode(), headers=headers, method="POST")
    with urlopen(request, timeout=120) as response:
        value = json.load(response)
    assert value.get("native_checkpoint_sha256") == EXPECTED_CHECKPOINT, (
        "Endpoint must identify the tested native checkpoint; an old serving model is not this integration test")
    assert isinstance(value.get("sources"), list)
    return value


def assert_entity(value, expected, forbidden):
    cited = value.get("citations", value["sources"])
    assert cited, "A follow-up must retrieve evidence for its resolved entity"
    assert any(mentions(item.get("title", ""), expected) for item in cited)
    assert not any(mentions(item.get("title", ""), forbidden) for item in cited)


def test_explicit_client_history_followup_entity_switch_and_no_cross_request_memory():
    species_a = os.environ.get("STAC_TEST_SPECIES_A", "Bào ngư hình bầu dục")
    species_b = os.environ.get("STAC_TEST_SPECIES_B", "Ba bét lông")
    first = f"{species_a} có đặc điểm nhận dạng như thế nào?"
    assert_entity(ask(first, []), species_a, species_b)
    followup = "Nó phân bố ở đâu?"
    assert_entity(ask(followup, [first]), species_a, species_b)
    switched = f"Chuyển sang {species_b}, đặc điểm nhận dạng là gì?"
    assert_entity(ask(switched, [first, followup]), species_b, species_a)
    assert_entity(ask(followup, [first, followup, switched]), species_b, species_a)
    # An independent request supplies no prior entity: it must not inherit either client history.
    isolated = ask(followup, [])
    assert isolated.get("status") == "insufficient_evidence"
    assert not isolated["sources"]
