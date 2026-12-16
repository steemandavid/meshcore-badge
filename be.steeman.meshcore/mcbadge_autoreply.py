"""Automatic answer to test messages: what counts as one, and the reply text.

People send "test" to a channel (or to a contact) to see whether the mesh carries their
message. With the setting "test_reply" on, the badge answers such a message with where it was
heard, how many repeaters it came through and their hashes, e.g.
"@[Bob] ack Dendermonde 2 hops 2f,5b".

Only one answer per test on a channel: badges with the same answer text ("ack
Dendermonde") are one team. Each waits a delay of its own before it answers (reply_delay_ms:
a slot picked by its node hash, plus a little randomness), and a badge that hears a team mate's
answer to the same sender first drops its own (answered_by_team). A DM goes to one node only,
so it needs none of this. A badge with another text (another town) still answers: its hops and
path are other news.

Pure Python, so it is testable on the desktop; the manager keeps the state (rate limits, the
queue of replies) and sends them.
"""

WORD = "test"
CHANNEL = "#test"       # the only channel where a test is answered (not #public, not others)
DEFAULT_TEXT = "ack"     # the reply when "test_reply_text" is empty
MAX_TEXT = 40                 # characters of the user's own part of the reply
PER_SENDER_S = 60             # one reply per sender and chat per this many seconds
GAP_MS = 3000                 # between two replies
# The wait before an answer on a channel: DELAY_MIN_MS (the repeaters around are still flooding
# the test itself), then one of SLOTS slots of SLOT_MS picked by the node hash, then up to
# JITTER_MS. A slot is long enough for a team mate's answer to reach us through a repeater
# (its airtime, the repeater's random hold-off and its own airtime: about 3 s on EU Narrow), so
# badges in different slots never both answer. Two in the same slot (1 in SLOTS) can.
DELAY_MIN_MS = 2500
SLOTS = 5
SLOT_MS = 4000
JITTER_MS = 1000
DM_DELAY_MS = 2500            # a DM answer: nobody else answers it, so no slot
MAX_PENDING = 3


def answers_on(channel):
    """True for the channel where tests are answered: #test (any case)."""
    return (channel or "").lower() == CHANNEL


def is_test(text):
    """True when `text` holds the word "test" (any case), not as part of a longer word:
    "Test 123", "#test", "test!" and "test1" count, "testing", "contest" and "attest" do not."""
    low = (text or "").lower()
    if low.startswith("@["):
        # a reply to someone: "@[Test] received ..." must not count (nor start a ping-pong)
        end = low.find("]")
        low = low[end + 1:] if end > 0 else low
    i = low.find(WORD)
    while i >= 0:
        before = low[i - 1] if i > 0 else " "
        end = i + len(WORD)
        after = low[end] if end < len(low) else " "
        if not before.isalpha() and not after.isalpha():
            return True
        i = low.find(WORD, i + 1)
    return False


def reply_delay_ms(node_hash, rand_byte, dm=False):
    """Milliseconds to wait before answering: see SLOTS. rand_byte: 0..255."""
    jitter = (int(rand_byte) & 0xFF) * JITTER_MS // 255
    if dm:
        return DM_DELAY_MS + jitter
    return DELAY_MIN_MS + (int(node_hash or 0) % SLOTS) * SLOT_MS + jitter


def answered_by_team(text, own_text):
    """The name a channel message answers when it is a test answer with the same answer text
    as ours (a team mate's: "@[Bob] ack Dendermonde 2 hops 2f,5b"), else None."""
    text = text or ""
    if not text.startswith("@["):
        return None
    end = text.find("] ")
    if end < 3:
        return None
    head = (clean_text(own_text) or DEFAULT_TEXT) + " "
    rest = text[end + 2:]
    if not rest.startswith(head):
        return None
    rest = rest[len(head):]
    if not (rest[:1].isdigit() or rest.startswith("direct")):
        return None                  # "ack Dendermonde-Oost ...": another team's text
    return text[2:end]


def format_path(path, hash_size=1):
    """The repeaters' hashes, first to last, as hex separated by commas: "2f,5b,33" (or
    "2f4a,5b11" with 2-byte hashes). "" for no path."""
    path = bytes(path or b"")
    size = max(1, int(hash_size or 1))
    return ",".join(path[i:i + size].hex() for i in range(0, len(path) - size + 1, size))


def clean_text(value):
    """The user's part of the reply: one line, at most MAX_TEXT characters; "" = default."""
    text = " ".join(("" if value is None else str(value)).split())
    return text[:MAX_TEXT].strip()


def build_reply(text, hops, path=b"", hash_size=1, snr=None, direct=False, mention=None,
                room=None):
    """The reply to a test message: "@[Bob] ack Dendermonde 3 hops 2f,5b,33".

    text: the user's part ("ack Dendermonde"), "" = DEFAULT_TEXT. hops/path/hash_size: the
    received copy's path ("0 hops direct" when heard without repeaters). direct: it came by a direct route,
    which uses up its path on the way, so the hops are not known ("direct route"). snr is not
    in the reply. mention: the sender's name on a channel (the reply starts with "@[name]",
    which MeshCore apps show as a mention). room: bytes the reply may take; a path that does
    not fit is cut, ending in "..."."""
    head = clean_text(text) or DEFAULT_TEXT
    if mention:
        head = "@[%s] %s" % (mention, head)
    if direct:
        out = "%s direct route" % head
    else:
        hops = int(hops or 0)
        hops_txt = "%d hop%s" % (hops, "" if hops == 1 else "s")
        route = format_path(path, hash_size) if hops else ""
        if not hops:
            return _fit("%s 0 hops direct" % head, room)     # no repeaters: no path to show
        out = ("%s %s %s" % (head, hops_txt, route)) if route else ("%s %s" % (head, hops_txt))
        if room is not None and len(out.encode("utf-8")) > room and route:
            # too long: shorten the path from the end
            hashes = route.split(",")
            while len(hashes) > 1:
                hashes.pop()
                out = "%s %s %s,..." % (head, hops_txt, ",".join(hashes))
                if len(out.encode("utf-8")) <= room:
                    return out
            out = "%s %s" % (head, hops_txt)
    return _fit(out, room)


def _fit(out, room):
    """out cut to room bytes (None: no limit)."""
    if room is None:
        return out
    while out and len(out.encode("utf-8")) > room:
        out = out[:-1]
    return out


def _num(v):
    """7.5 -> "7.5", 7.0 -> "7", -3.25 -> "-3.2"."""
    try:
        v = round(float(v), 1)
    except (TypeError, ValueError):
        return "?"
    if v == int(v):
        return "%d" % int(v)
    return "%.1f" % v
