# Third-party notices

This app adapts and interoperates with the following third-party works. The four code and
reference works are each used under the MIT License; their original copyright notices are
reproduced below, followed by the MIT license text (identical for all four). The bundled
font is used under the SIL Open Font License 1.1.

## MeshCore for MicroPythonOS (org.fri3d.meshcore)
Copyright (c) 2025 lucid-void
https://github.com/lucid-void/fri3d-meshcore

This app (`be.steeman.meshcore`) is a fork of lucid-void's MeshCore app for the Fri3d Camp
2026 badge, at v0.6.0 (commit `23af1a9`). The protocol codecs, the radio manager, the
activities and the app icon all originate there; the changes made in this fork are listed in
the repository's commit history.

## python-pure25519
Copyright (c) 2015 Brian Warner and contributors
https://github.com/warner/python-pure25519

Ed25519 field/point arithmetic and EdDSA sign/verify are vendored and adapted (made
pure-Python and MicroPython-compatible) in `be.steeman.meshcore/meshcore_crypto.py`.

## meshcore-pi
Copyright (c) 2025 Brian Widdas
https://github.com/brianwiddas/meshcore-pi

The X25519 shared-secret derivation and MeshCore's identity-key convention (a node's private
key is the 64-byte SHA512(seed)) were ported into `meshcore_crypto.py`. meshcore-pi was also
used as an independent cross-implementation reference to validate the packet, channel, advert
and direct-message codecs.

## MeshCore
Copyright (c) 2025 Scott Powell / rippleradios.com
https://github.com/ripplebiz/MeshCore

Used as the protocol / wire-format reference (packet header, group-channel and direct-message
crypto, advert layout, and the PATH/ACK acknowledgement format). No source code is copied; the
interoperable wire format is re-implemented in pure Python from the specification and source.

**The app icon** (`be.steeman.meshcore/icon_64x64.png`) is derived from the official MeshCore
wordmark, which ships in that MIT-licensed repository at `logo/meshcore.svg` and which the
MeshCore FAQ (7.4) makes available for use. The letterforms are the original ones, sliced
between the "H" and the "C" and stacked to fit a square icon; nothing was redrawn or
re-typeset. MESHCORE is a trademark of its owner: this app is an independent, community-built
client and is not affiliated with or endorsed by the MeshCore project.

## Archivo Narrow
Copyright 2019 The Archivo Narrow Project Authors
https://github.com/Omnibus-Type/ArchivoNarrow

Licensed under the SIL Open Font License, Version 1.1 -- **not** the MIT License that covers
the rest of this app. The full text ships with the font at
`be.steeman.meshcore/fonts/OFL.txt`, as the OFL requires.

`be.steeman.meshcore/fonts/ArchivoNarrow-Regular.ttf` is the upstream Regular (v3.002),
subset to Latin-1 plus common punctuation so it costs 17 KB instead of 91 KB on badge flash.
The OFL permits this: the font carries no Reserved Font Name, so the modified copy may keep
the family name. It is bundled and rendered, never sold on its own.

---

MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
