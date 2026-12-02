#!/usr/bin/env bash
# Aurora one-command install (R21): venv + editable install + PATH symlink.
# Mostly pure-python deps (Pillow is used for the startup logo), so macOS and Linux behave identically.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f config.yaml ] && [ -f config.yaml.example ]; then
    cp config.yaml.example config.yaml
    echo "→ created config.yaml from config.yaml.example — edit it for your own providers/models"
fi

# R583: under `curl ... | bash` stdin is the download pipe, so the questions below would hit its end and stop the
# install (set -e). Ask on the terminal instead; with no terminal at all, take the defaults.
if [ ! -t 0 ] && { : </dev/tty; } 2>/dev/null; then exec </dev/tty; fi

read -rp "Aurora data dir [~/.aurora]: " DATA_DIR || DATA_DIR=""
DATA_DIR="${DATA_DIR:-$HOME/.aurora}"
DATA_DIR="${DATA_DIR/#\~/$HOME}"
mkdir -p "$DATA_DIR"
printf '%s\n' "$DATA_DIR" > "$HOME/.aurora-path"
echo "→ AURORA_HOME = $DATA_DIR (recorded in ~/.aurora-path)"

PY="$(command -v python3)"
[ -d .venv ] || "$PY" -m venv .venv
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -e .

BIN_DIR="$HOME/.local/bin"
mkdir -p "$BIN_DIR"
# R602: a prebuilt aurora-rs from the GitHub release, checked against its .sha256, into this checkout's target/release
# (where a cargo build would put it). The release matching this version first, then the latest one.
fetch_core() {
    local t ver tmp url base
    case "$(uname -s)-$(uname -m)" in
        Linux-x86_64) t=x86_64-unknown-linux-gnu ;;
        Linux-aarch64 | Linux-arm64) t=aarch64-unknown-linux-gnu ;;
        Darwin-arm64) t=aarch64-apple-darwin ;;
        Darwin-x86_64) t=x86_64-apple-darwin ;;
        *) return 1 ;;
    esac
    command -v curl >/dev/null 2>&1 || return 1
    ver="$(./.venv/bin/python -c 'import aurora; print(aurora.__version__)' 2>/dev/null || true)"
    tmp="$(mktemp -d)"
    # the releases of the GitHub repo this checkout was cloned from (a fork gets its own)
    base="${AURORA_RELEASES_URL:-}"
    if [ -z "$base" ]; then
        base="$(git config --get remote.origin.url 2>/dev/null \
            | sed -nE 's#^(git@github\.com:|ssh://git@github\.com/|https://github\.com/)([^/]+/[^/]+)$#\2#p' \
            | sed 's#\.git$##')"
        [ -n "$base" ] || { rm -rf "$tmp"; return 1; }
        base="https://github.com/$base/releases"
    fi
    for url in ${ver:+"$base/download/$ver"} "$base/latest/download"; do
        if curl -fsSL -o "$tmp/c.tar.gz" "$url/aurora-rs-$t.tar.gz" 2>/dev/null \
                && curl -fsSL -o "$tmp/c.sha256" "$url/aurora-rs-$t.tar.gz.sha256" 2>/dev/null; then
            local want got
            want="$(cut -d' ' -f1 "$tmp/c.sha256")"
            got="$({ sha256sum "$tmp/c.tar.gz" 2>/dev/null || shasum -a 256 "$tmp/c.tar.gz"; } | cut -d' ' -f1)"
            if [ -n "$want" ] && [ "$want" = "$got" ] && tar -xzf "$tmp/c.tar.gz" -C "$tmp" aurora-rs; then
                mkdir -p target/release
                mv -f "$tmp/aurora-rs" target/release/aurora-rs
                chmod +x target/release/aurora-rs
                touch target/release/aurora-rs
                rm -rf "$tmp"
                return 0
            fi
            echo "→ the downloaded Rust core failed its checksum; not using it"
        fi
    done
    rm -rf "$tmp"
    return 1
}

# R508: the agent loop runs in Rust (aurora-rs); R700: without it, no turn runs
if command -v cargo >/dev/null 2>&1; then
    echo "→ building the Rust core (cargo build --release; a few minutes the first time)"
    if cargo build --release --quiet -p aurora-cli; then
        echo "→ Rust core: $(pwd)/target/release/aurora-rs"
    elif fetch_core; then
        echo "→ the Rust core did not build; using the prebuilt one: $(pwd)/target/release/aurora-rs"
    else
        echo "✗ the Rust core did not build and there is no prebuilt one: Aurora cannot run turns until it does" >&2
        exit 1
    fi
elif fetch_core; then
    echo "→ Rust core (prebuilt, no Rust toolchain needed): $(pwd)/target/release/aurora-rs"
else
    echo "✗ no prebuilt core for this machine: install Rust (https://rustup.rs) and run ./install.sh again" >&2
    exit 1
fi
ln -sf "$(pwd)/.venv/bin/aurora" "$BIN_DIR/aurora"
echo "→ symlinked $BIN_DIR/aurora"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "⚠ $BIN_DIR is not on your PATH — add it to your shell profile" ;;
esac

echo
KEY_LINES="$(./.venv/bin/aurora key status 2>/dev/null || true)"
if echo "$KEY_LINES" | grep -q ': not set$' \
        && ! echo "$KEY_LINES" | grep -qv ': not set$'; then
    echo "No API key is configured yet:"
    echo "$KEY_LINES" | sed 's/^/  /'
    read -rp "Set one up now? [y/N] " SETUP_KEY || SETUP_KEY=""
    if [[ "$SETUP_KEY" =~ ^[Yy]$ ]]; then
        KEY_NAMES="$(echo "$KEY_LINES" | cut -d: -f1)"
        if [ "$(echo "$KEY_NAMES" | wc -l)" -eq 1 ]; then
            ENV_NAME="$KEY_NAMES"
        else
            echo "Which key?"
            select ENV_NAME in $KEY_NAMES; do [ -n "$ENV_NAME" ] && break; done
        fi
        ./.venv/bin/aurora key set "$ENV_NAME"
    fi
fi

# Optional document tools: Aurora tells the model about the ones it finds (engine._converters_hint), so it can turn
# Word/HTML into PDF and read or write photo metadata. Offered one at a time; nothing is installed without a yes.
offer_tools() {
    local pm missing=() name pkg cmds c have ans
    if command -v apt-get >/dev/null 2>&1; then pm=apt
    elif command -v brew >/dev/null 2>&1; then pm=brew
    else return 0; fi
    # name | apt package | brew package | commands that mean it is already there
    while IFS='|' read -r name apt_pkg brew_pkg cmds; do
        have=""
        for c in $cmds; do command -v "$c" >/dev/null 2>&1 && have=1; done
        [[ "$name" == LibreOffice* ]] && [ -e /Applications/LibreOffice.app ] && have=1
        [[ "$name" == Chromium* ]] && [ -e "/Applications/Google Chrome.app" ] && have=1
        [[ "$name" == pandas* ]] && python3 -c 'import pandas, openpyxl' 2>/dev/null && have=1
        [ -n "$have" ] && continue
        [ "$pm" = brew ] && [ "$brew_pkg" = - ] && continue     # no brew package: pip install it if wanted
        pkg="$apt_pkg"; [ "$pm" = brew ] && pkg="$brew_pkg"
        missing+=("$name|$pkg")
    done <<'TOOLS'
LibreOffice (Word, Excel, PowerPoint -> PDF)|libreoffice|--cask libreoffice|soffice libreoffice
Chromium (HTML -> PDF, exactly as the page looks)|chromium|--cask chromium|chromium chromium-browser google-chrome google-chrome-stable
ExifTool (read and write photo metadata)|libimage-exiftool-perl|exiftool|exiftool
Pandoc (Markdown -> Word or PDF)|pandoc|pandoc|pandoc
ImageMagick + HEIC (resize photos, iPhone HEIC -> JPG)|imagemagick libheif-examples|imagemagick libheif|magick convert
qpdf (split, extract and rotate PDF pages)|qpdf|qpdf|qpdf
OCRmyPDF (make scanned PDFs searchable)|ocrmypdf|ocrmypdf|ocrmypdf
FFmpeg (audio and video conversion)|ffmpeg|ffmpeg|ffmpeg
qrencode (QR codes)|qrencode|qrencode|qrencode
pandas + openpyxl (read and write Excel/CSV)|python3-pandas python3-openpyxl|-|
TOOLS
    [ "${#missing[@]}" -eq 0 ] && return 0
    echo
    echo "Optional tools Aurora can use (not installed yet):"
    for m in "${missing[@]}"; do
        name="${m%%|*}"; pkg="${m#*|}"
        read -rp "  Install ${name}? [y/N] " ans || ans=""
        [[ "$ans" =~ ^[Yy]$ ]] || continue
        if [ "$pm" = apt ]; then
            # shellcheck disable=SC2086
            sudo apt-get install -y $pkg || echo "  → could not install $pkg; Aurora works without it"
        else
            # shellcheck disable=SC2086
            brew install $pkg || echo "  → could not install $pkg; Aurora works without it"
        fi
    done
}
offer_tools

# Pre-installed skills (notes.DEFAULT_SKILLS): only into a new Aurora with no notes yet
AURORA_HOME="$DATA_DIR" ./.venv/bin/python -c 'from aurora.web import notes; n = notes.seed_defaults(); n and print(f"→ added {n} built-in skill note(s): Notes → Skills")' || true

echo
echo "Done. Next:"
echo "  aurora key set            # store your OpenRouter/local key (keyring/encrypted)"
echo "  aurora                    # run"
