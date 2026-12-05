"""Desktop CPython tests for channel keys and meshcore://channel links, and a private channel
shared between two nodes.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_links.py

The link format is what the official MeshCore app scans (docs/qr_codes.md), so a key that is
parsed slightly wrong does not fail loudly: the channel just stays silent on one side.
"""

import binascii

import meshcore_advert as ma
import meshcore_channel as mc
from meshcore_channel import Channel, encode_group_text, decode_group_text


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_channel_links():
    secret = binascii.unhexlify("8b3387e9c5cdea6ac9e5edbaa115cd72")
    uri = ma.channel_share_uri("Fri3d Team", secret)
    _assert(uri == "meshcore://channel/add?name=Fri3d+Team&secret=8b3387e9c5cdea6ac9e5edbaa115cd72", uri)
    # the documented example, as the app writes it
    _assert(ma.parse_channel_uri("meshcore://channel/add?name=Public&secret=8b3387e9c5cdea6ac9e5edbaa115cd72")
            == ("Public", binascii.b2a_base64(secret).decode().strip(), None))
    name, psk, err = ma.parse_channel_uri(
        "Join us: MESHCORE://Channel/Add?name=Caf%c3%a9+crew&secret=" + secret.hex())
    _assert(err is None and name == "Café crew", (name, err))
    _assert(ma.normalize_channel_key(psk) == (psk, None))
    _assert(ma.parse_channel_uri("meshcore://channel/add?name=%23test&secret=deadbeef") == ("#test", "", None))
    _assert(ma.parse_channel_uri("meshcore://channel/add?name=x&secret=zz") == (None, None, "the link has no valid channel key"))
    _assert(ma.parse_channel_uri("meshcore://channel/add?secret=8b3387e9c5cdea6ac9e5edbaa115cd72") == (None, None, "the link has no channel name"))
    _assert(ma.parse_channel_uri("meshcore://contact/add?name=x") == (None, None, "not a channel link"))
    # not a link at all: the caller treats the text as a plain key
    _assert(ma.parse_channel_uri("8b3387e9c5cdea6ac9e5edbaa115cd72") == (None, None, None))
    _assert(ma.parse_channel_uri("") == (None, None, None))
    print("links: ok")


def test_key_spellings_agree():
    hexkey = "0123456789abcdef0123456789abcdef"
    b64 = binascii.b2a_base64(binascii.unhexlify(hexkey)).decode().strip()
    _assert(ma.normalize_channel_key(hexkey) == (b64, None))
    _assert(ma.normalize_channel_key(hexkey.upper()) == (b64, None))
    _assert(ma.normalize_channel_key(b64) == (b64, None))
    _assert(ma.normalize_channel_key("  %s  " % b64) == (b64, None))
    _assert(ma.normalize_channel_key("") == ("", None))
    for bad in ("xyz", "0123456789abcdef0123456789abcde", "8b3387e9c5cdea6ac9e5edbaa115cd7"):
        _assert(ma.normalize_channel_key(bad)[1], bad)
    # the Public channel's key, spelled in hex, is the Public channel
    _assert(ma.normalize_channel_key("8b3387e9c5cdea6ac9e5edbaa115cd72")[0] == mc.PUBLIC_GROUP_PSK_B64)
    print("key spellings: ok")


def test_private_channel_roundtrip_between_two_nodes():
    # node A creates the channel and shares the link; node B joins from the link only
    key = binascii.b2a_base64(binascii.unhexlify("a57f1c0d2e9b8476654433221100feed")).decode().strip()
    a = Channel.from_psk_base64("Team", key)
    _assert(a.kind == "private", a.kind)
    _, psk, err = ma.parse_channel_uri(ma.channel_share_uri("Team", a.secret[:16]))
    _assert(err is None)
    b = Channel.from_psk_base64("Team", psk)
    _assert(b.secret == a.secret and b.hash == a.hash)
    payload = encode_group_text(a, "badge_d747", "private hello", 0x662d5a10)
    got = decode_group_text(payload, (mc.PUBLIC_CHANNEL, Channel.from_hashtag_name("Team"), b))
    _assert(got and got["channel"] == "Team" and got["text"] == "private hello", got)
    # and nobody who only knows the name can read it
    _assert(decode_group_text(payload, (Channel.from_hashtag_name("Team"),)) is None)
    print("private channel: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
