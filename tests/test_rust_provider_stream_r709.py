"""R709: the core's provider client and the Python one read the same reply the same way."""
import json

import pytest

from aurora.providers.openai_compat import OpenAICompatProvider
from tests.test_rust_compat_r482 import _Model, _records, _run, _setup, _sse, aurora_rs  # noqa: F401


def _ev(*events):
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"


REPLIES = {
    "plain": _sse({"content": "olá "}, {"content": "✓ 😀"}),
    "role first, empty pieces": _sse({"role": "assistant", "content": ""}, {"content": None}, {"content": "a"}),
    "keep-alives": ": ping\n\n" + _sse({"content": "x"}),
    "crlf": _sse({"content": "x y"}).replace("\n", "\r\n"),
    "usage in the last choice": _ev({"choices": [{"delta": {"content": "hi"}}]},
                                    {"choices": [{"delta": {}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 12, "completion_tokens": 3}}),
    "no usage": _ev({"choices": [{"delta": {"content": "hi"}, "finish_reason": "stop"}]}),
    "reasoning": _sse({"reasoning_content": "hmm"}, {"content": "answer"}),
    "extra fields": _ev({"id": "1", "x": [1], "choices": [{"index": 0, "delta": {"content": "z", "foo": 1}}]}),
}


@pytest.mark.parametrize("name", REPLIES)
def test_same_text_and_usage(aurora_rs, tmp_path, name):  # noqa: F811
    model = _Model([REPLIES[name], REPLIES[name]])
    try:
        py = OpenAICompatProvider("local", {"type": "openai", "base_url": model.url})
        want = py.turn("local", [{"role": "user", "content": "q"}], "", None, lambda t: None, lambda: False)
        home, work, _cfg, env = _setup(tmp_path, model.url)
        p = _run([aurora_rs, "-t", "q", "--yes"], env, work)
    finally:
        model.close()
    assert p.returncode == 0, p.stderr
    rec = next(r for r in _records(home)[1] if r["event"] == "assistant")
    assert rec["text"] == want.text and want.text
    if want.input_tokens:
        assert (rec["input_tokens"], rec["output_tokens"]) == (want.input_tokens, want.output_tokens)
