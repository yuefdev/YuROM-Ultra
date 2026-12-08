# SPDX-License-Identifier: GPL-3.0-or-later
import importlib
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class MediaRetrieverTests(unittest.TestCase):
    def test_legacy_colour_api_is_added_without_changing_existing_methods(self):
        self.assertIsNotNone(importlib.util.find_spec('s10_media_retriever'),
                             'The stock Video Player calls the removed semGetFrameAtTime colour API')
        module = importlib.import_module('s10_media_retriever')
        original = '''.class public Landroid/media/MediaMetadataRetriever;
.super Ljava/lang/Object;

.method public getFrameAtTime(JILandroid/media/MediaMetadataRetriever$BitmapParams;)Landroid/graphics/Bitmap;
    .locals 1
    const/4 v0, 0
    return-object v0
.end method

.method public native semSetVideoSize(IIZZ)V
.end method
'''
        patched = module.patch(original)
        self.assertEqual(patched.replace(module.METHOD, ''), original)
        self.assertEqual(patched.count('semGetFrameAtTime(JII)'), 1)
        self.assertIn('getFrameAtTime(JILandroid/media/MediaMetadataRetriever$BitmapParams;)', module.METHOD)
        self.assertIn('Bitmap$Config;->RGB_565:', module.METHOD)
        self.assertIn('Bitmap$Config;->ARGB_8888:', module.METHOD)
        self.assertNotIn('0x10', module.METHOD)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'MediaMetadataRetriever.smali').write_text(patched)
            subprocess.run(['smali', 'a', '-a', '35', '-j', '1', '-o', str(root / 'classes.dex'),
                            str(root / 'MediaMetadataRetriever.smali')], check=True, capture_output=True)
        for unsupported in (patched, original.replace('semSetVideoSize', 'changedVideoSize'),
                            original.replace('getFrameAtTime(JI', 'getFrameAtTime(II')):
            with self.assertRaises(ValueError):
                module.patch(unsupported)


if __name__ == '__main__':
    unittest.main()
