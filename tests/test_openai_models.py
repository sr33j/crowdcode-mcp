"""Incident 2875dac3 (2026-12-12): OpenAI retired gpt-5-mini on 2026-12-11.

Every call to it answered 404 `model_not_found`, and the gpt-5.4 models that
replace it answer 400 `unsupported_value` to `reasoning_effort: "minimal"`.
Search fell back to retrieval silently; the cron's summaries (286 of 286) and
capability tree (49 of 49) failed every call and reported `RuntimeError`.

The stand-in below answers as OpenAI did on 2026-12-12: the model list and
both error bodies are copied from its responses to the backend's key
(tests/fixtures/openai_2026-12-12.json). Each model call path runs through its
public function, with the ledger in a real PostgreSQL schema.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from crowdcode import capability_tree, cron, llm_budget, openai_models, relevant
from crowdcode import settings as settings_mod
from crowdcode.request_screen import screen_request
from crowdcode.settings import get_settings
from crowdcode.summaries import summarize_service_reviews
from tests.test_shared_wallet_db import db  # noqa: F401 - fixture

OPENAI = json.loads((Path(__file__).parent / "fixtures" / "openai_2026-12-12.json").read_text())


class OpenAIOnDecember12:
    """Serves the model list OpenAI served that day; refuses what it refused, with its bodies."""

    def __init__(self) -> None:
        self.accepted: list[dict] = []
        self.refused: list[tuple[int, dict]] = []
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: dict) -> None:
                out = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def do_GET(self):  # noqa: N802
                assert self.path.endswith("/models")
                self._send(200, {"object": "list",
                                 "data": [{"id": m, "object": "model"} for m in OPENAI["models"]]})

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                model = body["model"]
                if model not in OPENAI["models"]:
                    error = OPENAI["errors"]["retired_model"]
                    stand_in.refused.append((error["status"], body))
                    self._send(error["status"], json.loads(
                        json.dumps(error["body"]).replace("gpt-5-mini", model)))
                    return
                # The gpt-5.x models that are left take none|low|medium|high|xhigh.
                if body.get("reasoning_effort") == "minimal" and model.startswith("gpt-5."):
                    error = OPENAI["errors"]["minimal_effort"]
                    stand_in.refused.append((error["status"], body))
                    self._send(error["status"], error["body"])
                    return
                stand_in.accepted.append(body)
                system = body["messages"][0]["content"]
                content = ({"verdict": "accept", "note": "ok"} if "screen service requests" in system
                           else {"pros": ["answers quickly"], "cons": [], "watch_out": []})
                self._send(200, {"choices": [{"message": {"content": json.dumps(content)}}],
                                 "usage": {"prompt_tokens": 400, "completion_tokens": 60}})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def openai(db, monkeypatch):  # noqa: F811
    _, schema, url = db
    monkeypatch.setenv("DATABASE_URL", f"{url}?options=-csearch_path%3D{schema}")
    monkeypatch.setattr(settings_mod, "load_dotenv", lambda *a, **k: None)
    stand_in = OpenAIOnDecember12()
    monkeypatch.setenv("OPENAI_BASE_URL", stand_in.url)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    for name in ("OPENAI_MODEL", "CROWDCODE_FIND_MODEL", "CROWDCODE_PROPOSAL_MODEL", "CROWDCODE_SCREEN_MODEL",
                 "CROWDCODE_TREE_MODEL", "CROWDCODE_TREE_PROPOSER_MODEL", "CROWDCODE_LLM_DAILY_USD",
                 *(f"CROWDCODE_LLM_{job.upper()}_DAILY_USD" for job in llm_budget.JOB_CAPS)):
        monkeypatch.delenv(name, raising=False)
    yield stand_in
    stand_in.close()


REVIEW = {"rating": 4, "payment_verified": True, "created_at": "2026-12-01T00:00:00+00:00",
          "reason": "Returned the transcript in under a minute.", "task_context": None}


def test_every_model_call_reaches_a_model_openai_serves_with_an_effort_it_takes(openai, monkeypatch):
    settings = get_settings()
    # Review summaries (the cron's service_summaries job).
    assert summarize_service_reviews("Example transcription API", [REVIEW]) is not None
    # The capability tree's classifier (capability_tree job) and its policy proposer.
    tree = capability_tree.openai_chat(settings, openai_models.configured()["CROWDCODE_TREE_MODEL"])
    assert tree("classify", {"items": []}, {}) == {"pros": ["answers quickly"], "cons": [], "watch_out": []}
    proposer = capability_tree.openai_chat(settings, openai_models.configured()["CROWDCODE_TREE_PROPOSER_MODEL"],
                                           job="tree_evolve")
    proposer("propose", {"policy": {}}, {})
    # find_paid_service's rewrite and pick, the call an agent waits for.
    relevant.openai_chat()("rewrite", {"task": "transcribe a podcast episode with speaker labels"}, {})
    # request_service's screen, then its fallback once the screen's share is spent.
    assert screen_request({"output": "a speaker-labelled transcript"}).verdict == "accept"
    monkeypatch.setenv("CROWDCODE_LLM_SCREEN_DAILY_USD", "0")
    assert screen_request({"output": "a speaker-labelled transcript"}).verdict == "accept"

    assert openai.refused == []
    assert {body["model"] for body in openai.accepted} <= set(OPENAI["models"])


def test_the_cron_names_a_retired_model_before_any_job_calls_it(openai, monkeypatch):
    # Render still set OPENAI_MODEL=gpt-5-mini on both services when it was retired.
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5-mini")
    with pytest.raises(openai_models.ModelRetired) as retired:
        cron.run_models(None)
    assert "OPENAI_MODEL=gpt-5-mini" in str(retired.value)
    assert cron.error_label(retired.value) == "ModelRetired"
    assert cron.jobs()[0] is cron.run_models

    monkeypatch.delenv("OPENAI_MODEL")
    cron.run_models(None)  # every model the defaults choose is served


def test_no_key_is_a_failure_not_a_silent_pass(openai, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(openai_models.ModelsNotConfigured):
        cron.run_models(None)
