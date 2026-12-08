#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Host unit and toolchain round-trip tests for s10_photo_assist_fix."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
CHECKOUT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import s10_photo_assist_fix as paf
import s10_r8_apps as r8_apps
from s10_services_display_frp import ZIPALIGN_REL


SAMPLE_PHOTOREMASTER_CLIENT_SMALI = """.class public Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;
.super Ljava/lang/Object;
.source "PhotoRemasterServiceClient.java"

.field private blacklist mConnection:Landroid/content/ServiceConnection;
.field private blacklist mContext:Landroid/content/Context;
.field private blacklist mDisconnectionRequested:Z
.field private blacklist mIsBound:Z

.method private blacklist getServiceReturnValue()Landroid/os/Bundle;
    .registers 2
    const/4 v0, 0x0
    return-object v0
.end method

.method public declared-synchronized blacklist bind()V
    .registers 6

    monitor-enter p0

    :try_start_1
    iget-object v0, p0, Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;->mContext:Landroid/content/Context;

    if-nez v0, :cond_15

    const-string v0, "PhotoRemasterServiceClient"

    const-string v1, "Context is null."

    invoke-static {v0, v1}, Lcom/samsung/android/photoremaster/util/LogUtil;->e(Ljava/lang/String;Ljava/lang/String;)V
    :try_end_13
    .catchall {:try_start_1 .. :try_end_13} :catchall_4b

    monitor-exit p0

    return-void

    :cond_15
    :try_start_15
    iget-boolean v0, p0, Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;->mIsBound:Z

    if-eqz v0, :cond_22

    const-string v0, "PhotoRemasterServiceClient"

    const-string v1, "Already Bound."

    invoke-static {v0, v1}, Lcom/samsung/android/photoremaster/util/LogUtil;->i(Ljava/lang/String;Ljava/lang/String;)V
    :try_end_20
    .catchall {:try_start_15 .. :try_end_20} :catchall_4b

    monitor-exit p0

    return-void

    :cond_22
    :try_start_22
    new-instance v0, Landroid/content/Intent;

    invoke-direct {v0}, Landroid/content/Intent;-><init>()V

    const-string v1, "com.samsung.android.photoremasterservice"

    const-string v2, "com.samsung.android.photoremasterservice.PhotoRemasterService"

    invoke-virtual {v0, v1, v2}, Landroid/content/Intent;->setClassName(Ljava/lang/String;Ljava/lang/String;)Landroid/content/Intent;

    const/4 v1, 0x0

    iput-boolean v1, p0, Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;->mDisconnectionRequested:Z

    iget-object v1, p0, Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;->mContext:Landroid/content/Context;

    invoke-static {}, Ljava/util/concurrent/Executors;->newSingleThreadExecutor()Ljava/util/concurrent/ExecutorService;

    move-result-object v2

    iget-object v3, p0, Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;->mConnection:Landroid/content/ServiceConnection;

    const/4 v4, 0x1

    invoke-virtual {v1, v0, v4, v2, v3}, Landroid/content/Context;->bindService(Landroid/content/Intent;ILjava/util/concurrent/Executor;Landroid/content/ServiceConnection;)Z

    invoke-direct {p0}, Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;->getServiceReturnValue()Landroid/os/Bundle;

    const-string v0, "PhotoRemasterServiceClient"

    const-string v1, "Service Binding is finished."

    invoke-static {v0, v1}, Lcom/samsung/android/photoremaster/util/LogUtil;->i(Ljava/lang/String;Ljava/lang/String;)V

    iput-boolean v4, p0, Lcom/samsung/android/photoremasterservice/PhotoRemasterServiceClient;->mIsBound:Z
    :try_end_49
    .catchall {:try_start_22 .. :try_end_49} :catchall_4b

    monitor-exit p0

    return-void

    :catchall_4b
    move-exception v0

    :try_start_4c
    monitor-exit p0
    :try_end_4d
    .catchall {:try_start_4c .. :try_end_4d} :catchall_4b

    throw v0
.end method
"""

SAMPLE_PROGRESS_CLIENT_SMALI = """.class public Lcom/samsung/android/photoremasterservice/ProgressUpdateClient;
.super Ljava/lang/Object;
.source "ProgressUpdateClient.java"

.field private blacklist mConnection:Landroid/content/ServiceConnection;
.field private blacklist mContext:Landroid/content/Context;
.field private blacklist mIsBound:Z

.method private blacklist getServiceReturnValue()Landroid/os/Bundle;
    .registers 2
    const/4 v0, 0x0
    return-object v0
.end method

.method private declared-synchronized blacklist bind()V
    .registers 6

    monitor-enter p0

    :try_start_1
    iget-object v0, p0, Lcom/samsung/android/photoremasterservice/ProgressUpdateClient;->mContext:Landroid/content/Context;

    if-nez v0, :cond_15

    const-string v0, "ProgressUpdateClient"

    const-string v1, "Context is null."

    invoke-static {v0, v1}, Lcom/samsung/android/photoremaster/util/LogUtil;->e(Ljava/lang/String;Ljava/lang/String;)V
    :try_end_13
    .catchall {:try_start_1 .. :try_end_13} :catchall_48

    monitor-exit p0

    return-void

    :cond_15
    :try_start_15
    iget-boolean v0, p0, Lcom/samsung/android/photoremasterservice/ProgressUpdateClient;->mIsBound:Z

    if-eqz v0, :cond_22

    const-string v0, "ProgressUpdateClient"

    const-string v1, "Already bound."

    invoke-static {v0, v1}, Lcom/samsung/android/photoremaster/util/LogUtil;->i(Ljava/lang/String;Ljava/lang/String;)V
    :try_end_20
    .catchall {:try_start_15 .. :try_end_20} :catchall_48

    monitor-exit p0

    return-void

    :cond_22
    :try_start_22
    new-instance v0, Landroid/content/Intent;

    invoke-direct {v0}, Landroid/content/Intent;-><init>()V

    const-string v1, "com.samsung.android.photoremasterservice"

    const-string v2, "com.samsung.android.photoremasterservice.PhotoRemasterService"

    invoke-virtual {v0, v1, v2}, Landroid/content/Intent;->setClassName(Ljava/lang/String;Ljava/lang/String;)Landroid/content/Intent;

    iget-object v1, p0, Lcom/samsung/android/photoremasterservice/ProgressUpdateClient;->mContext:Landroid/content/Context;

    invoke-static {}, Ljava/util/concurrent/Executors;->newSingleThreadExecutor()Ljava/util/concurrent/ExecutorService;

    move-result-object v2

    iget-object v3, p0, Lcom/samsung/android/photoremasterservice/ProgressUpdateClient;->mConnection:Landroid/content/ServiceConnection;

    const/4 v4, 0x1

    invoke-virtual {v1, v0, v4, v2, v3}, Landroid/content/Context;->bindService(Landroid/content/Intent;ILjava/util/concurrent/Executor;Landroid/content/ServiceConnection;)Z

    invoke-direct {p0}, Lcom/samsung/android/photoremasterservice/ProgressUpdateClient;->getServiceReturnValue()Landroid/os/Bundle;

    const-string v0, "ProgressUpdateClient"

    const-string v1, "Service binding is finished."

    invoke-static {v0, v1}, Lcom/samsung/android/photoremaster/util/LogUtil;->i(Ljava/lang/String;Ljava/lang/String;)V

    iput-boolean v4, p0, Lcom/samsung/android/photoremasterservice/ProgressUpdateClient;->mIsBound:Z
    :try_end_46
    .catchall {:try_start_22 .. :try_end_46} :catchall_48

    monitor-exit p0

    return-void

    :catchall_48
    move-exception v0

    :try_start_49
    monitor-exit p0
    :try_end_4a
    .catchall {:try_start_49 .. :try_end_4a} :catchall_48

    throw v0
.end method
"""

SAMPLE_LOGUTIL_SMALI = """.class public Lcom/samsung/android/photoremaster/util/LogUtil;
.super Ljava/lang/Object;

.method public static blacklist e(Ljava/lang/String;Ljava/lang/String;)V
    .registers 2
    return-void
.end method

.method public static blacklist i(Ljava/lang/String;Ljava/lang/String;)V
    .registers 2
    return-void
.end method
"""


def _build_synthetic_matting_tflite(
    *,
    input_channels: int = 4,
    trailing_logistic: bool = True,
    extra_logit_consumer: bool = False,
) -> tuple[bytes, bytes, bytes]:
    fb = paf._FlatBufferBuilder()
    weight_bytes = b"\x01\x02\x03\x04" * 16
    bias_bytes = b"\x05\x06\x07\x08" * 4

    buf_offs = [
        fb.table(1, []),
        fb.table(1, [(0, "off", fb.bytes_vec(weight_bytes, data_align=16))]),
        fb.table(1, [(0, "off", fb.bytes_vec(bias_bytes, data_align=16))]),
    ]
    bufs_vec = fb.tbl_vec(buf_offs)

    tensor_offs = [
        paf._emit_tensor(fb, [1, 64, 64, input_channels], 0, 0, "images.1"),
        paf._emit_tensor(fb, [1, 1, 1, input_channels], 0, 1, "conv_weight"),
        paf._emit_tensor(fb, [1], 0, 2, "conv_bias"),
        paf._emit_tensor(fb, [1, 64, 64, 1], 0, 0, "conv_out"),
        paf._emit_tensor(fb, [1, 64, 64, 1], 0, 0, "fuse_transform_66"),
        paf._emit_tensor(fb, [1, 64, 64, 1], 0, 0, "62"),
    ]
    tensors_vec = fb.tbl_vec(tensor_offs)

    conv_opt = fb.table(4, [(0, "u8", 0), (1, "i32", 1), (2, "i32", 1), (3, "u8", 0)])
    reshape_opt = fb.table(1, [(0, "off", fb.i32_vec([1, 64, 64, 1]))])
    ops = [
        paf._emit_operator(fb, 0, [0, 1, 2], [3], 1, conv_opt),
        paf._emit_operator(fb, 1, [3], [4], paf._OPT_RESHAPE, reshape_opt),
    ]
    if extra_logit_consumer:
        ops.append(paf._emit_operator(fb, 1, [4], [3], paf._OPT_RESHAPE, fb.table(1, [(0, "off", fb.i32_vec([1, 64, 64, 1]))])))
    if trailing_logistic:
        ops.append(paf._emit_operator(fb, 2, [4], [5], 0, 0))
    else:
        ops.append(paf._emit_operator(fb, 1, [4], [5], paf._OPT_RESHAPE, fb.table(1, [(0, "off", fb.i32_vec([1, 64, 64, 1]))])))
    ops_vec = fb.tbl_vec(ops)

    sg_off = fb.table(
        5,
        [
            (0, "off", tensors_vec),
            (1, "off", fb.i32_vec([0])),
            (2, "off", fb.i32_vec([5])),
            (3, "off", ops_vec),
            (4, "off", fb.str_val("main_graph")),
        ],
    )
    sgs_vec = fb.tbl_vec([sg_off])

    oc_offs = [
        fb.table(4, [(0, "i8", 3), (3, "i32", 3)]),   # CONV_2D
        fb.table(4, [(0, "i8", 22), (3, "i32", 22)]), # RESHAPE
        fb.table(4, [(0, "i8", 14), (3, "i32", 14)]), # LOGISTIC
    ]
    ocs_vec = fb.tbl_vec(oc_offs)

    root_off = fb.table(
        5,
        [
            (0, "u32", 3),
            (1, "off", ocs_vec),
            (2, "off", sgs_vec),
            (3, "off", fb.str_val("synthetic matting")),
            (4, "off", bufs_vec),
        ],
    )
    return fb.finish(root_off, b"TFL3"), weight_bytes, bias_bytes


class PhotoAssistFixTests(unittest.TestCase):
    def test_patch_bind_smali_clients_and_idempotency(self) -> None:
        for fn, text, tag in (
            (paf.patch_photoremaster_service_client_smali, SAMPLE_PHOTOREMASTER_CLIENT_SMALI, "PhotoRemasterServiceClient"),
            (paf.patch_progress_update_client_smali, SAMPLE_PROGRESS_CLIENT_SMALI, "ProgressUpdateClient"),
        ):
            patched, changed = fn(text)
            self.assertTrue(changed)
            self.assertIn("move-result v0", patched)
            self.assertIn("if-nez v0, :cond_yurom_bind_ok_", patched)
            self.assertIn("invoke-interface {v2}, Ljava/util/concurrent/ExecutorService;->shutdownNow()Ljava/util/List;", patched)
            self.assertIn(f'const-string v0, "{tag}"', patched)
            self.assertIn('const-string v1, "Failed to bind service."', patched)
            self.assertIn("goto :cond_yurom_bind_exit_", patched)
            self.assertLess(patched.index("Failed to bind service."), patched.index("->getServiceReturnValue()"))

            reparsed, changed2 = fn(patched)
            self.assertFalse(changed2)
            self.assertEqual(reparsed, patched)

    def test_patch_bind_smali_fail_closed_on_unexpected_layout(self) -> None:
        with self.assertRaises(ValueError):
            paf.patch_photoremaster_service_client_smali(".class public Lfoo;\n")

    def test_adapt_matting_tflite_rewrites_io_preserves_weights_and_aligns_buffers(self) -> None:
        src, weight_bytes, bias_bytes = _build_synthetic_matting_tflite()
        out = paf.adapt_matting_tflite_to_ailasso(src)
        summary = paf.inspect_tflite_summary(out)

        self.assertEqual(summary["schema_version"], 3)
        self.assertEqual(summary["subgraphs"], 1)
        self.assertEqual(
            summary["inputs"],
            [
                {"index": 7, "name": "ailasso_input_image", "type": "FLOAT32", "shape": [1, 64, 64, 3]},
                {"index": 8, "name": "ailasso_input_mask", "type": "FLOAT32", "shape": [1, 64, 64, 3]},
            ],
        )
        self.assertEqual(
            summary["outputs"],
            [{"index": 4, "name": "fuse_transform_66", "type": "FLOAT32", "shape": [1, 64, 64, 1]}],
        )
        self.assertEqual(summary["first_op_codes"], [49, 49, 2])
        self.assertEqual(summary["last_op_code"], 22)
        self.assertEqual(summary["misaligned_16b_buffers"], 0)

        r = paf._FlatBufferReader(out)
        rt = r.u32(0)
        bufs = r.field_table_vec(rt, 4)
        self.assertEqual(r.field_u8_vec(bufs[1], 0), weight_bytes)
        self.assertEqual(r.field_u8_vec(bufs[2], 0), bias_bytes)
        self.assertEqual(r.field_u8_vec(bufs[3], 0), struct.pack("<i", 3))

        sg = r.field_table_vec(rt, 2)[0]
        ops = r.field_table_vec(sg, 3)
        # Op 2 concatenates [r(11), g(10), b(9), mask_ch1(13)] into original tensor 0 with axis=3
        self.assertEqual(r.field_i32_vec(ops[2], 1), [11, 10, 9, 13])
        self.assertEqual(r.field_i32_vec(ops[2], 2), [0])
        concat_opt = r.field_offset(ops[2], 4) + r.u32(r.field_offset(ops[2], 4))
        self.assertEqual(r.i32(r.field_offset(concat_opt, 0)), 3)
        # SplitOptions num_splits=3 and preserved ReshapeOptions new_shape=[1,64,64,1]
        split_opt = r.field_offset(ops[0], 4) + r.u32(r.field_offset(ops[0], 4))
        self.assertEqual(r.i32(r.field_offset(split_opt, 0)), 3)
        reshape_opt = r.field_offset(ops[4], 4) + r.u32(r.field_offset(ops[4], 4))
        self.assertEqual(r.field_i32_vec(reshape_opt, 0), [1, 64, 64, 1])

    def test_adapt_matting_tflite_fail_closed_cases(self) -> None:
        with self.assertRaises(ValueError):
            paf.adapt_matting_tflite_to_ailasso(b"not-a-tflite")
        bad_ch, _, _ = _build_synthetic_matting_tflite(input_channels=3)
        with self.assertRaises(ValueError):
            paf.adapt_matting_tflite_to_ailasso(bad_ch)
        no_log, _, _ = _build_synthetic_matting_tflite(trailing_logistic=False)
        with self.assertRaises(ValueError):
            paf.adapt_matting_tflite_to_ailasso(no_log)
        extra_use, _, _ = _build_synthetic_matting_tflite(extra_logit_consumer=True)
        with self.assertRaises(ValueError):
            paf.adapt_matting_tflite_to_ailasso(extra_use)

    def test_install_ailasso_model_bundle_permissions_and_idempotency(self) -> None:
        src_bytes, _, _ = _build_synthetic_matting_tflite()
        with tempfile.TemporaryDirectory() as tmp:
            sys_dir = Path(tmp) / "system"
            sys_dir.mkdir()
            with self.assertRaises(FileNotFoundError):
                paf.install_ailasso_model_bundle(sys_dir)

            src_model = sys_dir / paf.AILASSO_MATTING_MODEL_REL
            src_model.parent.mkdir(parents=True)
            src_model.write_bytes(src_bytes)

            rep1 = paf.install_ailasso_model_bundle(sys_dir)
            self.assertTrue(rep1["changed"])
            self.assertTrue(rep1["info_changed"])
            self.assertTrue(rep1["model_changed"])

            info_path = sys_dir / paf.AILASSO_INFO_REL
            model_path = sys_dir / paf.AILASSO_MODEL_REL
            info = json.loads(info_path.read_text(encoding="utf-8"))
            self.assertTrue(info["version"].startswith("5."))
            self.assertEqual(info["runtime"], "cpu")
            self.assertEqual(info["model_name"], "ailasso")
            self.assertEqual(stat.S_IMODE(info_path.parent.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(info_path.stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(model_path.stat().st_mode), 0o644)
            if hasattr(os, "getxattr"):
                try:
                    self.assertEqual(os.getxattr(model_path, "security.selinux"), r8_apps.SYSTEM_FILE_SELINUX)
                except OSError as exc:
                    if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENODATA):
                        raise

            rep2 = paf.install_ailasso_model_bundle(sys_dir)
            self.assertFalse(rep2["changed"])
            self.assertFalse(rep2["info_changed"])
            self.assertFalse(rep2["model_changed"])

    def test_patch_srib_cnn_snap_open_idempotent_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sys_dir = Path(tmp) / "system"
            sys_dir.mkdir()
            with self.assertRaises(FileNotFoundError):
                paf.patch_srib_cnn_snap_open(sys_dir)

            so_path = sys_dir / paf.SRIB_CNN_INTERFACE_REL
            so_path.parent.mkdir(parents=True)
            so_path.write_bytes(b"hdr" + paf.SRIB_SNAP_OPENV5_ORIG + b"tail")

            rep1 = paf.patch_srib_cnn_snap_open(sys_dir)
            self.assertTrue(rep1["changed"])
            self.assertEqual(rep1["status"], "patched")
            self.assertEqual(so_path.read_bytes(), b"hdr" + paf.SRIB_SNAP_OPENV3_PATCH + b"tail")
            self.assertEqual(stat.S_IMODE(so_path.stat().st_mode), 0o644)
            if hasattr(os, "getxattr"):
                try:
                    self.assertEqual(os.getxattr(so_path, "security.selinux"), paf.SYSTEM_LIB_SELINUX)
                except OSError as exc:
                    if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENODATA):
                        raise

            rep2 = paf.patch_srib_cnn_snap_open(sys_dir)
            self.assertFalse(rep2["changed"])
            self.assertEqual(rep2["status"], "already_patched")

            # Fail closed on missing or duplicate instruction sequences
            so_path.write_bytes(b"hdr" + paf.SRIB_SNAP_OPENV5_ORIG + paf.SRIB_SNAP_OPENV5_ORIG)
            with self.assertRaises(ValueError):
                paf.patch_srib_cnn_snap_open(sys_dir)
            so_path.write_bytes(b"unexpected-binary")
            with self.assertRaises(ValueError):
                paf.patch_srib_cnn_snap_open(sys_dir)

    def test_end_to_end_configure_and_check_with_smali_and_zipalign(self) -> None:
        zipalign_bin = CHECKOUT / ZIPALIGN_REL
        self.assertTrue(zipalign_bin.is_file(), f"Missing zipalign binary: {zipalign_bin}")

        src_bytes, _, _ = _build_synthetic_matting_tflite()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_dir = root / "system"
            (sys_dir / "framework").mkdir(parents=True)
            matting_dst = sys_dir / paf.AILASSO_MATTING_MODEL_REL
            matting_dst.parent.mkdir(parents=True)
            matting_dst.write_bytes(src_bytes)

            smali_src = root / "smali_in"
            (smali_src / "com/samsung/android/photoremasterservice").mkdir(parents=True)
            (smali_src / "com/samsung/android/photoremaster/util").mkdir(parents=True)
            (smali_src / "com/samsung/android/photoremasterservice/PhotoRemasterServiceClient.smali").write_text(
                SAMPLE_PHOTOREMASTER_CLIENT_SMALI, encoding="utf-8"
            )
            (smali_src / "com/samsung/android/photoremasterservice/ProgressUpdateClient.smali").write_text(
                SAMPLE_PROGRESS_CLIENT_SMALI, encoding="utf-8"
            )
            (smali_src / "com/samsung/android/photoremaster/util/LogUtil.smali").write_text(
                SAMPLE_LOGUTIL_SMALI, encoding="utf-8"
            )
            classes_dex = root / "classes.dex"
            subprocess.run(["smali", "a", "-a", "35", "-o", str(classes_dex), str(smali_src)], check=True)

            fw_jar = sys_dir / paf.FRAMEWORK_REL
            raw_jar = root / "raw_framework.jar"
            with zipfile.ZipFile(raw_jar, "w") as zf:
                zf.write(classes_dex, "classes.dex")
                zf.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
            subprocess.run([str(zipalign_bin), "-f", "-p", "4", str(raw_jar), str(fw_jar)], check=True)

            (sys_dir / "vendor" if False else sys_dir / paf.SRIB_CNN_INTERFACE_REL).parent.mkdir(parents=True, exist_ok=True)
            (sys_dir / paf.SRIB_CNN_INTERFACE_REL).write_bytes(b"\x7fELF" + paf.SRIB_SNAP_OPENV5_ORIG + b"\x00")

            pre = paf.inspect_system_status(sys_dir)
            self.assertEqual(pre["status"], "unpatched")
            self.assertTrue(pre["srib_cnn_snap_present"])
            self.assertFalse(pre["srib_cnn_snap_patched"])

            rep1 = paf.configure(CHECKOUT, sys_dir, zipalign_bin=zipalign_bin)
            self.assertTrue(rep1["framework_photoremaster_bind"]["changed"])
            self.assertTrue(rep1["ailasso_bundle"]["changed"])
            self.assertTrue(rep1["srib_cnn_snap_open"]["changed"])
            subprocess.run([str(zipalign_bin), "-c", "-p", "4", str(fw_jar)], check=True)

            post = paf.inspect_system_status(sys_dir)
            self.assertEqual(post["status"], "patched")
            self.assertTrue(post["srib_cnn_snap_patched"])

            rep2 = paf.configure(CHECKOUT, sys_dir, zipalign_bin=zipalign_bin)
            self.assertFalse(rep2["framework_photoremaster_bind"]["changed"])
            self.assertFalse(rep2["ailasso_bundle"]["changed"])
            self.assertFalse(rep2["srib_cnn_snap_open"]["changed"])

            with self.assertRaises(ValueError):
                paf.configure(CHECKOUT, CHECKOUT / paf.READ_ONLY_REL)


if __name__ == "__main__":
    unittest.main()
