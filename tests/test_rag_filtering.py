from __future__ import annotations

import json
import urllib.error
from io import BytesIO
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
    modes = ["off", "low", "medium", "high", "on"]
    captured_payloads: list[dict] = []

    def fake_urlopen(req, timeout=180.0):
        captured_payloads.append(json.loads(req.data.decode("utf-8")))
        return _fake_ollama_stream_response("Risposta sintetica [1].")

    sample = [(1, _make_result(1, 0.8, "Fonte 1"))]

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        for mode in modes:
            ssn.synthesize_answer_ollama(
                query="machine learning python",
                results=sample,
                model="qwen3.5:9b",
                stream_output=False,
                think_mode=mode,
            )

    assert len(captured_payloads) == len(modes)

    predicts: list[int] = []
    for mode, payload in zip(modes, captured_payloads, strict=True):
        assert "think" in payload
        if mode == "off":
            assert payload["think"] is not True
        predict_val = payload.get("options", {}).get("num_predict", payload.get("num_predict"))
        assert predict_val is not None
        predicts.append(predict_val)

    for prev_val, curr_val in zip(predicts, predicts[1:]):
        assert curr_val >= prev_val


class _FakeNDJSONResponse:
    def __init__(self, lines: list[dict]) -> None:
        raw = "".join(json.dumps(item) + "\n" for item in lines).encode("utf-8")
        self._stream = BytesIO(raw)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def readline(self):
        return self._stream.readline()

    def read(self):
        return self._stream.read()

    def __iter__(self):
        return iter(self._stream.readline, b"")


def test_synthesize_answer_streaming_chunks(capsys):
    chunks = [
        {"response": "Prima parte ", "done": False},
        {"response": "seconda parte [1].", "done": True},
    ]

    def fake_urlopen(req, timeout=180.0):
        return _FakeNDJSONResponse(chunks)

    sample = [(1, _make_result(1, 0.9, "Fonte Streaming"))]

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        answer = ssn.synthesize_answer_ollama(
            query="domanda streaming",
            results=sample,
            model="qwen3.5:9b",
            stream_output=True,
            think_mode="off",
        )

    captured = capsys.readouterr()
    combined_out = captured.out + captured.err
    assert "Prima parte" in combined_out or "Prima parte" in str(answer)
    assert "seconda parte" in combined_out or "seconda parte" in str(answer)


def test_synthesize_answer_timeout_handling():
    sample = [(1, _make_result(1, 0.9, "Fonte Timeout"))]
    seen_timeouts: list[float | None] = []

    def fake_urlopen_timeout(req, timeout=None):
        seen_timeouts.append(timeout)
        raise TimeoutError("simulated Ollama timeout")

    with patch("urllib.request.urlopen", side_effect=fake_urlopen_timeout):
        try:
            ssn.synthesize_answer_ollama(
                query="domanda timeout",
                results=sample,
                model="qwen3.5:9b",
                timeout=12.5,
                stream_output=False,
                think_mode="off",
            )
            raise AssertionError("Attesa RuntimeError in caso di TimeoutError su urlopen")
        except RuntimeError as exc:
            assert "12.5" in str(exc) or "Timeout" in str(exc)

    assert seen_timeouts == [12.5]


def test_synthesize_answer_url_error_handling():
    sample = [(1, _make_result(1, 0.9, "Fonte URLError"))]

    def fake_urlopen_urlerror(req, timeout=None):
        raise urllib.error.URLError("Connection refused")

    with patch("urllib.request.urlopen", side_effect=fake_urlopen_urlerror):
        try:
            ssn.synthesize_answer_ollama(
                query="domanda urlerror",
                results=sample,
                model="qwen3.5:9b",
                stream_output=False,
                think_mode="off",
            )
            raise AssertionError("Attesa RuntimeError in caso di URLError su urlopen")
        except RuntimeError as exc:
            assert (
                "Connection refused" in str(exc) or "Ollama" in str(exc) or "qwen3.5:9b" in str(exc)
            )


def test_run_search_since_filters_by_updated_at(tmp_path):
    import numpy as np

    db_path = tmp_path / "test_index.sqlite"
    conn = ssn.init_sqlite(db_path)
    try:
        vec_old = np.array([1.0, 0.0, 0.0], dtype=np.float32)
        vec_new = np.array([0.0, 1.0, 0.0], dtype=np.float32)

        conn.execute(
            """
            INSERT INTO docs (page_id, title, source, topic, url, snippet, answer_notes, content_hash, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "page-old",
                "Nota vecchia",
                "Instagram",
                "Politica",
                "https://example.com/old",
                "Contenuto vecchio",
                "",
                "hash-old",
                "2026-12-01T10:00:00.000Z",
            ),
        )
        conn.execute(
            "INSERT INTO embeddings (page_id, dim, vector) VALUES (?, ?, ?)",
            ("page-old", int(vec_old.shape[0]), vec_old.tobytes()),
        )

        conn.execute(
            """
            INSERT INTO docs (page_id, title, source, topic, url, snippet, answer_notes, content_hash, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "page-new",
                "rossaperpendicolare — Meloni ad Atreju",
                "Instagram",
                "Politica",
                "https://www.instagram.com/reel/DgnWEj-tYdZ/",
                "rossaperpendicolare — Meloni ad Atreju",
                "",
                "hash-new",
                "2026-12-09T20:41:00.000Z",
            ),
        )
        conn.execute(
            "INSERT INTO embeddings (page_id, dim, vector) VALUES (?, ?, ?)",
            ("page-new", int(vec_new.shape[0]), vec_new.tobytes()),
        )
        conn.commit()
    finally:
        conn.close()

    with patch.object(
        ssn,
        "embed_texts_ollama",
        return_value=[np.array([0.0, 1.0, 0.0], dtype=np.float32)],
    ):
        results = ssn.run_search(
            query="rossaperpendicolare",
            top_k=5,
            since="2026-12-09",
            db_path=db_path,
        )

    assert len(results) == 1
    assert results[0].title.startswith("rossaperpendicolare")


def test_synthesize_answer_thinking_exhausts_num_predict(monkeypatch):
    import io

    import pytest

    import semantic_search_notion as mod

    nl = chr(10)
    raw_lines = (
        json.dumps({"thinking": "step 1", "done": False})
        + nl
        + json.dumps({"thinking": "step 2", "done": False})
        + nl
        + json.dumps({"done": True, "eval_count": 2048})
        + nl
    ).encode("utf-8")

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        mod.urllib.request, "urlopen", lambda req, timeout=180.0: _FakeResp(raw_lines)
    )
    item = mod.SearchResult(
        page_id="p1",
        title="Osiris",
        source="instagram",
        topic="AI",
        url="https://example.com/osiris",
        snippet="OSINT real time",
        answer_snippet="OSINT real time",
        score=0.8,
        vec_score=0.82,
        kw_score=0.75,
    )
    with pytest.raises(RuntimeError, match="Budget num_predict="):
        mod.synthesize_answer_ollama(
            query="intelligence open source",
            results=[item],
            model="qwen3.5:9b",
            think_mode="low",
            stream_output=False,
        )


def test_synthesize_answer_respects_max_chars_and_short_snippets(monkeypatch):
    import io

    import semantic_search_notion as mod

    nl = chr(10)
    payloads = []

    def _fake_urlopen(req, timeout=180.0):
        payloads.append(json.loads(req.data.decode("utf-8")))
        body = (json.dumps({"response": "Ok [1].", "done": True, "eval_count": 8}) + nl).encode(
            "utf-8"
        )

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        return _FakeResp(body)

    monkeypatch.setenv("OLLAMA_ANSWER_MAX_CHARS", "120")
    monkeypatch.setattr(mod.urllib.request, "urlopen", _fake_urlopen)

    long_txt = "Dettaglio tecnico. " * 20
    r1 = mod.SearchResult(
        page_id="p1",
        title="Fonte lunga",
        source="web",
        topic="AI",
        url="https://example.com/1",
        snippet="Corto",
        answer_snippet=long_txt,
        score=0.9,
        vec_score=0.9,
        kw_score=0.5,
    )
    r2 = mod.SearchResult(
        page_id="p2",
        title="Fonte vuota",
        source="web",
        topic="AI",
        url="https://example.com/2",
        snippet="",
        answer_snippet="",
        score=0.5,
        vec_score=0.5,
        kw_score=0.0,
    )

    ans = mod.synthesize_answer_ollama(
        query="dettaglio",
        results=[r1, r2],
        model="qwen3.5:9b",
        think_mode="off",
        stream_output=False,
    )
    assert ans == "Ok [1]."
    prompt = payloads[0]["prompt"]
    assert "Fonte vuota" in prompt
    assert long_txt[:120] in prompt
    assert long_txt[:200] not in prompt
