"""R698: session_search / session_read — ranking, privacy, the local-only gate, both cores."""
from tests import pytools
import json

import pytest

from aurora import recall, session, tools
from aurora.session import Session


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    recall._CACHE.clear()
    return tmp_path / "home"


def chat(sid, *pairs):
    s = Session(sid)
    for q, a in pairs:
        s.log("user", text=q, model="m")
        s.log("assistant", text=a, model="m")
    return s


CORPUS = {
    "aa01": ("How do I set up caddy with a wildcard certificate?", "Use the DNS challenge plugin in the Caddyfile."),
    "aa02": ("The docker container times out talking to postgres", "Raise the pool timeout and check the network."),
    "aa03": ("Plan a trip to Lisbon in spring", "Visit Alfama, Belem and take tram 28."),
    "aa04": ("Write a haiku about docker", "Whales carry boxes."),
    "aa05": ("Configuração do relógio na cozinha", "Acerte as horas no menu."),
    "aa06": ("Which sourdough hydration did we settle on", "Seventy two percent with a cold retard."),
    "aa07": ("Solar panel inverter keeps tripping", "The breaker rating is too low."),
    "aa08": ("Rename photos by exif date", "Use exiftool with a date pattern."),
}
EVAL = [("caddy wildcard", "aa01"), ("wildcard certificate DNS", "aa01"), ("docker postgres timeout", "aa02"),
        ("postgres container", "aa02"), ("trip lisbon", "aa03"), ("tram alfama", "aa03"), ("haiku docker", "aa04"),
        ("configuracao relogio", "aa05"), ("what did we decide about sourdough", "aa06"), ("sourdough hydraton", "aa06"),
        ("inverter tripping", "aa07"), ("solar breaker rating", "aa07"), ("exif photos", "aa08"), ("caddyfile", "aa01"),
        ("lisbno", "aa03"), ("cozinha horas", "aa05")]


@pytest.mark.parametrize("q,want", EVAL)
def test_the_right_chat_comes_first(home, q, want):
    for sid, pair in CORPUS.items():
        chat(sid, pair)
    assert recall.search(q)[0][0]["id"] == want


def test_full_matches_first_and_partials_say_what_is_missing(home):
    for sid, pair in CORPUS.items():
        chat(sid, pair)
    hits, _ = recall.search("docker postgres")
    assert [(h["id"], h["missing"]) for h in hits] == [("aa02", []), ("aa04", ["postgres"])]
    assert recall.search("zzzzqq")[0] == []
    assert recall.search("sourdoogh")[1] == {"sourdoogh": "sourdough"}


def test_title_counts_and_user_words_beat_replies(home):
    chat("bb01", ("hello", "the zeppelin is big")), chat("bb02", ("about the zeppelin", "ok sure"))
    assert recall.search("zeppelin")[0][0]["id"] == "bb02"
    assert recall.search("garden", titles={"bb01": "Garden"})[0][0]["id"] == "bb01"


def test_a_changed_log_is_read_again(home):
    s = chat("cc01", ("one", "two"))
    assert not recall.search("kangaroo")[0]
    import os
    s.log("user", text="kangaroo")
    os.utime(s.log_path, (2e9, 2e9))
    assert recall.search("kangaroo")[0]


def test_only_chat_text_is_ever_returned(home):
    s = chat("dd01", ("visible", "reply"))
    s.log("tool", name="x", output="walrus")
    for ev in ("thinking", "context_note", "bash", "side_ask", "side_answer"):
        s.log(ev, text="walrus", output="walrus")
    s.log("user", text="walrus", bootstrap=True)
    s.log("assistant", text="walrus")
    s.log("user", text="[Note: n]\nwalrus\n[End of note]\n\nreal question")
    assert not recall.search("walrus")[0]
    assert "walrus" not in recall.read("dd01", 0, 20)
    assert "real question" in recall.read("dd01", 0, 20)


def test_forgotten_and_retried_text_is_gone(home):
    s = chat("ee01", ("walrus one", "yes"))
    s.log("clear", forget=True)
    s.log("user", text="otter two")
    s.log("assistant", text="ok")
    s.log("web_retry", edited=True)
    s.log("user", text="beaver three")
    assert recall.turns("ee01") == [("user", "beaver three")]
    k = chat("ee02", ("kept badger", "yes"))
    k.log("clear")
    assert recall.search("badger")[0]


def test_rotated_parts_are_read(home, monkeypatch):
    monkeypatch.setattr(session, "SESSION_LOG_MAX_BYTES", 10)
    chat("ff01", ("first walrus", "a"), ("second otter", "b"))
    assert recall.search("walrus otter")[0][0]["missing"] == []


def test_secrets_are_masked(home):
    key = "ghp_" + "a1B2" * 10
    chat("gg01", (f"my walrus token {key}", "ok " + "x " * 120 + key))
    hits, _ = recall.search("walrus")
    assert key[:12] not in json.dumps(hits) and key[:12] not in recall.read("gg01")


def test_a_secret_at_the_length_limit_is_not_half_shown(home):
    key = "ghp_" + "a1B2" * 10
    chat("gg02", ("q " + "y " * ((recall.MAX_TURN - 20) // 2) + key, "ok"))
    assert "ghp_" not in recall.turns("gg02")[0][1]


def test_read_is_capped(home):
    chat("hh01", ("q", "y" * 20000))
    assert len(recall.read("hh01")) < recall.MAX_READ + 200
    assert recall.read("nope") is None


# ── the tools ────────────────────────────────────────────────────────────────
def engine(home, url="http://127.0.0.1:9/v1", extra=""):
    cfg = home / "config.yaml"
    cfg.write_text(f"providers:\n  p: {{type: openai, base_url: '{url}'}}\nmodels:\n  - {{provider: p, model: m}}\n"
                   f"runtime:\n  sandbox: off\n{extra}")
    from aurora.engine import Engine
    return Engine(str(cfg))


def names():
    return {s["name"] for s in tools.specs()}


def test_local_is_the_default_and_a_remote_model_is_refused(home):
    chat("aa01", CORPUS["aa01"])
    engine(home)
    assert "aa01" in pytools.run_tool("session_search", {"query": "caddy"})
    engine(home, "https://api.example.com/v1")
    for call in (("session_search", {"query": "caddy"}), ("session_read", {"id": "aa01"})):
        assert pytools.run_tool(*call).startswith("[skipped")
    engine(home, "https://api.example.com/v1", "  session_recall: all\n")
    assert "aa01" in pytools.run_tool("session_search", {"query": "caddy"})


@pytest.mark.parametrize("off", ["off", "'off'", "false"])
def test_off_hides_the_tools(home, off):
    engine(home, extra=f"  session_recall: {off}\n")
    assert not {"session_search", "session_read"} & names()
    assert recall.mode({"session_recall": "ALLL"}) == "local"


def test_live_and_hidden_chats_are_left_out(home):
    e = engine(home)
    e.session.log("user", text="walrus live")
    chat("aa01", ("walrus hidden", "x"))
    (home / "sessions" / "aa01.2.jsonl").write_text((home / "sessions" / "aa01.jsonl").read_text())
    (home / "web-chats.json").write_text('{"hidden": ["aa01"]}')
    assert "no past chat" in pytools.run_tool("session_search", {"query": "walrus"})
    for sid in ("aa01", e.session.id, "../config", "aa01.2", "AA01", "nope"):
        assert pytools.run_tool("session_read", {"id": sid}).startswith("[error")
    assert not pytools.needs_approval("session_search", {}) and not pytools.needs_approval("session_read", {})


def test_the_host_refuses_without_a_state(home, monkeypatch):
    from aurora import extensions
    from aurora.exthost import Host
    monkeypatch.delenv("AURORA_RECALL_STATE", raising=False)
    h = Host()
    h.load([str(extensions._BUNDLED_DIR / "recall_extension.py")], {"runtime": {"session_recall": "all"}})
    assert h.runners["session_search"](query="x").startswith("[skipped")
