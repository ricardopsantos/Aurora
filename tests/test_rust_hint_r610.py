"""R610: aurora-rs builds the same document-tools line."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_rust_core_mirrors_the_hint():
    rs = (ROOT / "crates/aurora-cli/src/main.rs").read_text()
    for needle in ("fn converters_hint()", "--no-sandbox --user-data-dir=/tmp/aurora-chrome", "qrencode", "qpdf",
                   "pandoc", '"pandas", "openpyxl"', "tools = converters_hint()"):
        assert needle in rs, needle
