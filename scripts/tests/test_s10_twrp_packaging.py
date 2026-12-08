#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Keep image chunk manifests exact without allocating a whole GiB to compress."""
import hashlib
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_s10_twrp as builder


class BoundedReader(io.BytesIO):
    def read(self, size=-1):
        if size < 0 or size > 4 * 1024 ** 2:
            raise MemoryError("Image packaging attempted an unbounded or GiB-sized read")
        return super().read(size)


class ImageChunkPackagingTests(unittest.TestCase):
    def test_bounded_reads_keep_chunk_bytes_offsets_hashes_and_short_tail(self):
        self.assertTrue(hasattr(builder, "write_image_chunks"), "The bounded-memory image packer is missing")
        chunk = 8 * 1024 ** 2
        data = bytes(range(256)) * (2 * chunk // 256) + b"tail!"
        source = mock.Mock()
        source.stat.return_value = SimpleNamespace(st_size=len(data))
        source.open.side_effect = lambda *args: BoundedReader(data)
        output = io.BytesIO()
        with mock.patch.object(builder, "CHUNK", chunk), zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            manifest = builder.write_image_chunks(archive, "system", source, hashlib.sha256(data).hexdigest())
        rows = [line.split() for line in manifest]
        self.assertEqual([row[1] for row in rows], ["0", "8", "16"])
        self.assertEqual([int(row[2]) for row in rows], [chunk, chunk, 5])
        output.seek(0)
        with zipfile.ZipFile(output) as archive:
            restored = []
            for index, row in enumerate(rows):
                self.assertEqual(row[0], "system")
                self.assertEqual(row[4], f"images/system/{index:04d}.part")
                payload = archive.read(row[4])
                self.assertEqual(hashlib.sha256(payload).hexdigest(), row[3])
                restored.append(payload)
            self.assertEqual(b"".join(restored), data)

    def test_truncated_image_is_not_accepted_as_a_complete_manifest(self):
        source = mock.Mock()
        source.stat.return_value = SimpleNamespace(st_size=16)
        source.open.side_effect = lambda *args: BoundedReader(b"short")
        with zipfile.ZipFile(io.BytesIO(), "w") as archive:
            with self.assertRaisesRegex(RuntimeError, "truncated"):
                builder.write_image_chunks(archive, "vendor", source, hashlib.sha256(b"expected content").hexdigest())

    def test_changed_image_bytes_are_rejected_even_when_chunk_hashes_are_self_consistent(self):
        data = b"new image content"
        source = mock.Mock()
        source.stat.return_value = SimpleNamespace(st_size=len(data))
        source.open.side_effect = lambda *args: BoundedReader(data)
        with zipfile.ZipFile(io.BytesIO(), "w") as archive:
            with self.assertRaisesRegex(RuntimeError, "changed while packaging"):
                builder.write_image_chunks(archive, "system", source, hashlib.sha256(b"old image content").hexdigest())


if __name__ == "__main__":
    unittest.main()
