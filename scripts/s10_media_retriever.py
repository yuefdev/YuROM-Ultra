# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore Samsung's legacy frame-colour API through the retained typed API."""
import re

OWNER = "Landroid/media/MediaMetadataRetriever;"
SIGNATURE = "semGetFrameAtTime(JII)Landroid/graphics/Bitmap;"
METHOD = '''
.method public whitelist semGetFrameAtTime(JII)Landroid/graphics/Bitmap;
    .locals 3

    if-ltz p3, :invalid_option
    const/4 v0, 0x3
    if-gt p3, v0, :invalid_option
    if-ltz p4, :invalid_colour
    const/4 v0, 0x1
    if-gt p4, v0, :invalid_colour

    new-instance v0, Landroid/media/MediaMetadataRetriever$BitmapParams;
    invoke-direct {v0}, Landroid/media/MediaMetadataRetriever$BitmapParams;-><init>()V
    if-eqz p4, :rgb565
    sget-object v1, Landroid/graphics/Bitmap$Config;->ARGB_8888:Landroid/graphics/Bitmap$Config;
    goto :colour_selected
    :rgb565
    sget-object v1, Landroid/graphics/Bitmap$Config;->RGB_565:Landroid/graphics/Bitmap$Config;
    :colour_selected
    invoke-virtual {v0, v1}, Landroid/media/MediaMetadataRetriever$BitmapParams;->setPreferredConfig(Landroid/graphics/Bitmap$Config;)V
    invoke-virtual {p0, p1, p2, p3, v0}, Landroid/media/MediaMetadataRetriever;->getFrameAtTime(JILandroid/media/MediaMetadataRetriever$BitmapParams;)Landroid/graphics/Bitmap;
    move-result-object v0
    return-object v0

    :invalid_colour
    new-instance v0, Ljava/lang/IllegalArgumentException;
    new-instance v1, Ljava/lang/StringBuilder;
    const-string v2, "Unsupported color format: "
    invoke-direct {v1, v2}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    invoke-virtual {v1, p4}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    invoke-virtual {v1}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v1
    invoke-direct {v0, v1}, Ljava/lang/IllegalArgumentException;-><init>(Ljava/lang/String;)V
    throw v0

    :invalid_option
    new-instance v0, Ljava/lang/IllegalArgumentException;
    new-instance v1, Ljava/lang/StringBuilder;
    const-string v2, "Unsupported option: "
    invoke-direct {v1, v2}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    invoke-virtual {v1, p3}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    invoke-virtual {v1}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v1
    invoke-direct {v0, v1}, Ljava/lang/IllegalArgumentException;-><init>(Ljava/lang/String;)V
    throw v0
.end method
'''


def patch(text):
    if (len(re.findall(r"^\.class .* " + re.escape(OWNER) + r"$", text, re.M)) != 1
            or SIGNATURE in text
            or len(re.findall(r"^\.method public [^\n]*getFrameAtTime\(JILandroid/media/MediaMetadataRetriever\$BitmapParams;\)Landroid/graphics/Bitmap;$", text, re.M)) != 1
            or len(re.findall(r"^\.method public native [^\n]*semSetVideoSize\(IIZZ\)V$", text, re.M)) != 1):
        raise ValueError("Expected the unmodified modern Samsung frame-retrieval contract")
    # Old native option bits no longer select RGB565; BitmapParams preserves its meaning.
    return text + METHOD
