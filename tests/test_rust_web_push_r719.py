"""R719: a reply interrupted by "send now" goes on right after the message that interrupted it."""
import pytest

from aurora.providers.base import ToolCall, TurnResult
from aurora.web import core
from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)


class Slow:
    """A provider whose first reply to `long` waits until it is stopped."""
    name, extra_body, on_think, notify, cache_prompt = "fake", {}, None, None, False

    def __init__(self, real, work_first):
        self.real, self.work_first, self.asked, self.waiting = real, work_first, [], False

    def __getattr__(self, k):
        return getattr(self.real, k)

    def turn(self, model, messages, system, tools, on_text, cancel):
        self.asked.append([m for m in messages])
        n = len(self.asked)
        if self.work_first and n == 1:
            return TurnResult(tool_calls=[ToolCall("c1", "list_dir", {"path": "."})], stop_reason="tool_calls")
        if n == 1 + self.work_first:
            self.waiting = True
            assert wait_for(cancel, 10)
            return TurnResult(stop_reason="cancelled")
        on_text("ok")
        return TurnResult(text="ok", stop_reason="end")


def _users(app):
    return [e["text"] for e in app.s.events if e["type"] == "user"]


@pytest.mark.parametrize("work_first", [0, 1])
def test_the_interrupted_message_goes_on_before_the_others(app, work_first):
    p = app.state["prov"] = Slow(app.state["prov"], work_first)
    assert call(app, "/api/send", {"text": "long"})[0] == 200
    assert wait_for(lambda: p.waiting, 20)
    for t in ("one", "two"):
        assert call(app, "/api/send", {"text": t})[0] == 200
    assert call(app, "/api/queue/now", {"position": 2, "text": "two"})[0] == 200
    assert wait_for(lambda: not app.s.busy, 30)
    go_on = core.CONTINUE + "long" if work_first else "long"
    assert _users(app) == ["long", "two", go_on, "one"]
    last = [m["content"] for m in app.e.messages if m["role"] == "user"]
    assert last == (["long"] if work_first else []) + ["two", go_on, "one"]
    q = []                                                        # what the page's list does with the events
    for e in app.s.events:
        if e["type"] == "queued":
            q.insert(e["position"] - 1, e["text"])
        elif e["type"] == "queue_first":
            q.insert(0, q.pop(e["position"] - 1))
        elif e["type"] == "user" and e["text"] in q:
            assert q.pop(0) == e["text"]
    assert q == []


def test_stop_after_send_now_stops_everything(app):
    p = app.state["prov"] = Slow(app.state["prov"], 0)
    call(app, "/api/send", {"text": "long"})
    assert wait_for(lambda: p.waiting, 20)
    call(app, "/api/send", {"text": "two"})
    with app.s.cond:
        pass
    app.s.send_queued_now(1, "two")
    app.s.stop()
    assert wait_for(lambda: not app.s.busy, 20)
    assert "long" not in _users(app)[1:]


def test_a_reply_that_had_ended_is_not_asked_again(app, monkeypatch):
    def send(text, fe, images=None, **k):
        if text == "long":
            assert wait_for(lambda: app.s._stop, 5)      # ended by itself just then: never asked whether to stop
    monkeypatch.setattr(app.e, "send", send)
    call(app, "/api/send", {"text": "long"})
    call(app, "/api/send", {"text": "two"})
    call(app, "/api/queue/now", {"position": 1, "text": "two"})
    assert wait_for(lambda: not app.s.busy)
    assert _users(app) == ["long", "two"]


def test_twice_and_then_back(app, monkeypatch):
    began = []

    def send(text, fe, images=None, **k):
        began.append(text)
        if text in ("a", "b") and began.count(text) == 1:
            assert wait_for(fe.cancelled, 5)
    monkeypatch.setattr(app.e, "send", send)
    call(app, "/api/send", {"text": "a"})
    call(app, "/api/send", {"text": "b"})
    call(app, "/api/queue/now", {"position": 1, "text": "b"})
    assert wait_for(lambda: began == ["a", "b"])
    call(app, "/api/send", {"text": "c"})
    assert [q[2] for q in app.s._queue] == ["a", "c"]
    call(app, "/api/queue/now", {"position": 2, "text": "c"})
    assert wait_for(lambda: not app.s.busy)
    assert began == ["a", "b", "c", "b", "a"]


def test_the_page_shows_the_order(browser, app, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    hold = []

    def send(text, fe, images=None, **k):
        if text == "long" and not hold:
            hold.append(1)
            assert wait_for(fe.cancelled, 10)
        elif text == "two":
            assert wait_for(lambda: len(hold) > 1, 10)
    monkeypatch.setattr(app.e, "send", send)
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k');")
    page.goto(app.base + "/")
    page.wait_for_function("typeof queued !== 'undefined'")
    assert wait_for(lambda: any(e["type"] == "reset" for e in app.s.events))
    for t in ("long", "one", "two"):
        call(app, "/api/send", {"text": t})
    page.wait_for_function("queued.join() === 'one,two'")
    page.locator("#queue button[aria-label='Answer this now, then go on with the reply']").nth(1).click()
    page.wait_for_function("queued.join() === 'long,one'")
    hold.append(1)
    assert wait_for(lambda: not app.s.busy)
    assert _users(app) == ["long", "two", "long", "one"]
    ctx.close()
