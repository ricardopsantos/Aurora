"""R711: the adversarial texts both scanners (the core's and the reference) must read the same way.

Tokens are built from pieces: no token-shaped literal sits in the source."""
TOKEN = "gh" + "p_" + "a" * 36
RANDOM = "aB3xY7qLmZ2p" + "Q8rT5vW9nK1"
PEM = "-----BEGIN RSA PRIV" + "ATE KEY-----\n"
END = "-----END RSA PRIV" + "ATE KEY-----"

BASES = [
    TOKEN, RANDOM, "AKIA" + "ABCDEFGHIJKLMNOP", "sk-ant-" + "api03-Abc9DefGhiJklMnoPqrStu", "sk_live_" + RANDOM,
    "Bearer " + RANDOM + "==", "Bearer\u00a0" + RANDOM, "Bearer\x1c" + RANDOM, "MY_API_KEY=x", "MY_API_KEY=\u00a0x",
    "my_to\u212aen=abc", "pa\u017f\u017fword=abc", "MY_API_KEY=\x1cx", "TOKEN=ñ", "DB_PASSWORD\u00a0=x", "TOKEN=\x85abc",
    "postgres://u:pä@h/x", "x://a\x1cb:c@h", "x://u:p\u00a0q@h", PEM + "MII\r\nx\n" + END, PEM + "MIIabc",
    PEM + "Ab1+" * 16 + "\n" + "cD2/" * 16, "export\tTOKEN=a", "550e8400-e29b-41d4-a716-" + "446655440000",
    "password=é(x)", "２０２６0710" + RANDOM,
]
WRAPS = [
    lambda t: t, lambda t: "é" + t, lambda t: t + "é", lambda t: "日本" + t + "語", lambda t: "\u200b" + t + "\u200b",
    lambda t: "\x1b[31m" + t + "\x1b[0m", lambda t: "\0" + t + "\0", lambda t: "a\r\n" + t + "\r\nb", lambda t: "\ufeff" + t,
    lambda t: "\u0301" + t, lambda t: "\u2028" + t + "\u2028x", lambda t: "\x85" + t, lambda t: "\x1c" + t + "\x1c",
    lambda t: t[:8] + "\u200b" + t[8:], lambda t: t[:8] + "\n" + t[8:], lambda t: '{"k":"' + t + '"}', lambda t: "٣" + t,
    lambda t: "\ud800" + t, lambda t: "https://h/?t=" + t, lambda t: "\v" + t + "\f", lambda t: t * 2, lambda t: "_" + t,
]
TEXTS = [w(b) for b in BASES for w in WRAPS]

MUST_FIND = ["é" + TOKEN, TOKEN + "é", "\u0301" + TOKEN, "日本" + TOKEN + "語", "\u200b" + TOKEN, "\x1b[31m" + TOKEN + "\x1b[0m",
             "\0" + TOKEN + "\0", "\u0301" + RANDOM, "٣" + RANDOM, PEM + "MII\r\nx\n" + END, PEM + "Ab1+" * 16, "Bearer\x1c" + RANDOM]
MUST_IGNORE = ["", "plain text", "commit 4f9c0a1b2c3d4e5f60718293a4b5c6d7e8f90123", "20260710_211200_report.txt", "password=None",
               "double-Esc-within-2s", "the line " + PEM + "starts a key", "PWD=/home/me", "naïve café ✓ 😀", "\u0301\u200b\0\x1c"]
