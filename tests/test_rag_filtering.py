from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import semantic_search_notion as ssn


def _make_result(
    idx: int,
    kw_score: float,
    title: str | None = None,
    score: float | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        title=title or f"Fonte {idx}",
        source="Notion",
        topic="AI & Machine Learning",
        url=f"https://example.com/{idx}",
        snippet=f"Estratto {idx}",
        answer_snippet=f"Estratto RAG {idx}",
        score=kw_score if score is None else score,
        vec_score=0.0,
        kw_score=kw_score,
    )


def _fake_ollama_stream_response(answer_text: str = "Risposta di test [1]."):
    lines = [
        json.dumps({"response": answer_text, "done": False}).encode("utf-8") + b"\n",
        json.dumps(
            {
                "response": "",
                "done": True,
                "load_duration": 100_000_000,
                "eval_count": 10,
                "eval_duration": 500_000_000,
            }
        ).encode("utf-8")
        + b"\n",
    ]
    cm = MagicMock()
    cm.__enter__.return_value = iter(lines)
    cm.__exit__.return_value = None
    return cm


def test_synthesize_answer_preserves_original_indices():
    captured_payloads: list[dict] = []

    def fake_urlopen(req, timeout=180.0):
        captured_payloads.append(json.loads(req.data.decode("utf-8")))
        return _fake_ollama_stream_response("Sintesi basata su [2] e [5].")

    r2 = _make_result(2, 0.667, "CS229")
    r5 = _make_result(5, 0.333, "Real Python")

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        out = ssn.synthesize_answer_ollama(
            query="machine learning python",
            results=[(2, r2), (5, r5)],
            model="qwen3.5:9b",
            stream_output=False,
            think_mode="off",
        )

    assert "Sintesi basata su [2] e [5]." in out
    assert len(captured_payloads) == 1
    prompt = captured_payloads[0]["prompt"]
    assert "[2] Titolo: CS229" in prompt
    assert "[5] Titolo: Real Python" in prompt
    assert "[1] Titolo: CS229" not in prompt


def test_cli_min_kw_and_max_sources_filtering():
    all_results = [
        _make_result(1, 1.000, "R1 kw=1.0"),
        _make_result(2, 0.667, "R2 kw=0.667"),
        _make_result(3, 0.333, "R3 kw=0.333"),
        _make_result(4, 0.000, "R4 kw=0.0"),
        _make_result(5, 0.500, "R5 kw=0.5"),
    ]
    seen_results_arg: list = []

    def fake_synthesize(**kwargs):
        seen_results_arg.append(kwargs["results"])
        return "OK"

    with (
        patch.object(ssn, "run_search", return_value=all_results),
        patch.object(ssn, "synthesize_answer_ollama", side_effect=fake_synthesize),
    ):
        rc = ssn.main(
            [
                "search",
                "machine learning python",
                "--top-k",
                "5",
                "--min-answer-kw",
                "0.5",
                "--max-answer-sources",
                "2",
                "--answer",
                "--think",
                "off",
            ]
        )

    assert rc == 0
    assert len(seen_results_arg) == 1
    passed_indices = [idx for idx, _ in seen_results_arg[0]]
    assert passed_indices == [1, 2]


def test_cli_fallback_when_all_kw_scores_are_zero():
    zero_results = [
        _make_result(1, 0.0, "Zero 1"),
        _make_result(2, 0.0, "Zero 2"),
        _make_result(3, 0.0, "Zero 3"),
    ]
    seen_results_arg: list = []

    def fake_synthesize(**kwargs):
        seen_results_arg.append(kwargs["results"])
        return "Fallback OK"

    with (
        patch.object(ssn, "run_search", return_value=zero_results),
        patch.object(ssn, "synthesize_answer_ollama", side_effect=fake_synthesize),
    ):
        rc = ssn.main(
            [
                "search",
                "machine learning python",
                "--top-k",
                "3",
                "--max-answer-sources",
                "3",
                "--answer",
                "--think",
                "off",
            ]
        )

    assert rc == 0
    assert len(seen_results_arg) == 1
    assert [idx for idx, _ in seen_results_arg[0]] == [1, 2, 3]


def test_synthesize_answer_sends_think_and_num_predict():
    captured_payloads: list[dict] = []

    def fake_urlopen(req, timeout=180.0):
        captured_payloads.append(json.loads(req.data.decode("utf-8")))
        return _fake_ollama_stream_response("Risposta sintetica [1].")

    sample = [(1, _make_result(1, 0.8, "Fonte 1"))]

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        ssn.synthesize_answer_ollama(
            query="machine learning python",
            results=sample,
            model="qwen3.5:9b",
            stream_output=False,
            think_mode="off",
        )
        ssn.synthesize_answer_ollama(
            query="machine learning python",
            results=sample,
            model="qwen3.5:9b",
            stream_output=False,
            think_mode="low",
        )

    assert len(captured_payloads) == 2
    off_payload, low_payload = captured_payloads

    off_predict = off_payload.get("options", {}).get("num_predict", off_payload.get("num_predict"))
    low_predict = low_payload.get("options", {}).get("num_predict", low_payload.get("num_predict"))

    assert "think" in off_payload
    assert "think" in low_payload
    assert off_payload["think"] is not True
    assert off_predict is not None
    assert low_predict is not None
    assert low_predict >= off_predict
