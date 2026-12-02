"""R661: the config editor hides a secret however config.yaml writes it, and puts it back on save."""
import pytest

from aurora import configedit as c

S = "S3KRETVALUE"
LEAKS = [
    f"a:\n  api_key: {S}#def\n", f'a:\n  password: "{S} #def"\n', f"a:\n  password: '{S} # x'  # why\n",
    f"a:\n  api_key: |\n    {S}\n    {S}2\nb: 1\n", f"a:\n  api_key: >-\n    # {S}\n\n    {S}\nb: 1\n",
    f"a:\n  api_key:\n    {S}\nb: 1\n", f'a:\n  token: "{S}\n    {S}"\nb: 1\n', f'a:\n  "api_key": {S}\n',
    f"a:\n  headers:\n    Authorization: Bearer {S}\n    x-api-key: {S}\n    Cookie: {S}\n",
    f'a: {{headers: {{Authorization: "Bearer {S}"}}}}\n', f"l:\n  - {{name: x, api_key: {S}}}\n",
    f"env:\n  - API_KEY={S}\n  - GITHUB_TOKEN={S}\n", f"c: run API_TOKEN={S} server\n",
    f'args: ["--token", "{S}"]\n', f"c: srv --api-key {S} --port 1\n", f"args:\n  - --password\n  - {S}\n",
    f'args: ["--header", "X: Bearer {S}"]\n', f"u: redis://:{S}@host/0\n",
]


@pytest.mark.parametrize("text", LEAKS)
def test_r661_hidden_and_put_back(text):
    shown = c.redact(text)
    assert S not in shown and c.HIDDEN in shown, shown
    assert c.restore(shown, text) == text


@pytest.mark.parametrize("text", [
    "a:\n  api_key_env: OPENROUTER_API_KEY\n  max_tokens: 4096\n  key_file: ~/k\n",
    "secret:\n  name: x\n", "a:\n  token:   # none yet\nb: 2\n", "c: srv --key-file /tmp/k --port 1\n",
    "models:\n  - {model: m, provider: p}\n", "note: a bearer of news\n",
])
def test_r661_ordinary_settings_stay_readable(text):
    assert c.redact(text) == text
