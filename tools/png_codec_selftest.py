#!/usr/bin/env python3
"""Self-test for the harness PNG codec: encode/decode roundtrips must be lossless. Runs in CI so a
broken codec can never silently invalidate the external harness's visual assertions."""
import importlib.util
import os
import sys

spec = importlib.util.spec_from_file_location(
    "api_tests", os.path.join(os.path.dirname(os.path.abspath(__file__)), "api-tests", "api_tests.py"))
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)

w, height = 32, 16
rgba = bytearray((i * 7 + 13) % 256 for i in range(w * height * 4))
png = h.encode_png_rgba(w, height, rgba)

dw, dh, out = h.decode_png_rgba_pixels(png)
assert (dw, dh) == (w, height), f"dimension roundtrip mismatch: {(dw, dh)}"
assert bytes(out) == bytes(rgba), "RGBA roundtrip mismatch"

# the screenshot decoder must agree on RGB content (it drops alpha)
rw, rh, rgb = h.decode_png_rgb(png)
assert (rw, rh) == (w, height), "RGB decode dimensions mismatch"
assert bytes(rgb[0::3]) == bytes(rgba[0::4]), "R channel disagrees"
assert bytes(rgb[1::3]) == bytes(rgba[1::4]), "G channel disagrees"
assert bytes(rgb[2::3]) == bytes(rgba[2::4]), "B channel disagrees"

# png_difference of a frame against itself must be exactly zero
diff = h.png_difference(png, png)
assert diff["changed"] == 0 and diff["fraction"] == 0.0, f"self-diff not zero: {diff}"

print("PNG codec self-test passed")
