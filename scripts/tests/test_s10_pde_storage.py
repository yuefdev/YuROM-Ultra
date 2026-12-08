#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Execute the real vold classifier under QEMU; isolate only libc string operations."""
import importlib.util
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
PATH = '/data/misc_ce/0/vold/user_keys/1b89aa98175dcb78d8c03fdda25f3b9682db9d114ff88c50bed8fdf954956bb9/secret'
KEEP_PATH = '/data/misc_ce/0/vold/user_keys/3b77744e68b154467252fed656476b729dd8a31f73a9bab91dc08f0912871804/secret'


def run_classifier(data, pde_level):
    cases = [(PATH, pde_level), (KEEP_PATH, pde_level), (PATH.replace('/0/', '/10/'), 2), (PATH + '/extra', 2),
             (PATH.replace('1b89aa98', '1b89aa99'), 2), ('/data/misc/vold/user_keys/ce/0/current', 1),
             ('/metadata/vold/secret', 0), ('/data/secret', 2), ('/data/current', 1), ('/data/secret-other', 2),
             (KEEP_PATH.replace('/0/', '/1/'), 2), (KEEP_PATH + 's', 2),
             (KEEP_PATH.replace('3b77744e', '3b77744f'), 2)]
    with tempfile.TemporaryDirectory(prefix='s10-pde-classifier-') as temporary:
        folder = Path(temporary)
        (folder / 'vold.bin').write_bytes(data)
        strings, entries = [], []
        for index, (path, level) in enumerate(cases):
            raw = path.encode()
            if len(raw) <= 22:
                obj = bytes([len(raw) * 2]) + raw + bytes(23 - len(raw))
                entries.append('.byte ' + ','.join(str(byte) for byte in obj) + '\n.quad ' + str(level))
            else:
                entries.append(f'.quad 1, {len(raw)}, string_{index}, {level}')
                strings.append(f'string_{index}: .asciz "{path}"')
        assembly = '''.section .start,"ax"
.global _start
_start:
    adrp x19, cases
    add x19, x19, :lo12:cases
    mov x20, #CASE_COUNT
next_case:
    mov x0, x19
    bl get_key_type
    ldr x1, [x19, #24]
    cmp x0, x1
    b.ne failed
    add x19, x19, #32
    subs x20, x20, #1
    b.ne next_case
    mov x0, #0
    b finish
failed:
    mov x0, x20
finish:
    mov x8, #93
    svc #0
.section .classifier,"ax"
get_key_type:
    .incbin "vold.bin", 0x5f16c, 0x108
.section .cave,"ax"
    .incbin "vold.bin", 0x159700, 0x200
.section .strlen,"ax"
    mov x1, x0
1:  ldrb w2, [x1], #1
    cbnz w2, 1b
    sub x0, x1, x0
    sub x0, x0, #1
    ret
.section .memchr,"ax"
1:  cbz x2, 3f
    ldrb w3, [x0]
    cmp w3, w1
    b.eq 2f
    add x0, x0, #1
    sub x2, x2, #1
    b 1b
3:  mov x0, #0
2:  ret
.section .strncmp,"ax"
1:  cbz x2, 3f
    ldrb w3, [x0], #1
    ldrb w4, [x1], #1
    sub w5, w3, w4
    cbnz w5, 2f
    cbz w3, 3f
    sub x2, x2, #1
    b 1b
2:  mov w0, w5
    ret
3:  mov x0, #0
    ret
.section .globals,"aw"
    .byte 12
    .asciz "/data/"
    .zero 16
.section .cases,"aw"
.balign 8
cases:
CASE_ENTRIES
CASE_STRINGS
'''.replace('CASE_COUNT', str(len(cases))).replace('CASE_ENTRIES', '\n'.join(entries)).replace('CASE_STRINGS', '\n'.join(strings))
        (folder / 'fixture.S').write_text(assembly)
        (folder / 'fixture.ld').write_text('''ENTRY(_start)
SECTIONS {
 . = 0x40000; .start : { *(.start) }
 . = 0x5f16c; .classifier : { *(.classifier) }
 . = 0x1565e0; .strlen : { *(.strlen) }
 . = 0x156b80; .memchr : { *(.memchr) }
 . = 0x156bb0; .strncmp : { *(.strncmp) }
 . = 0x159700; .cave : { *(.cave) }
 . = 0x164780; .globals : { *(.globals) }
 . = 0x170000; .cases : { *(.cases) }
}
''')
        subprocess.run(['aarch64-linux-gnu-as', '-o', 'fixture.o', 'fixture.S'], cwd=folder, check=True, capture_output=True)
        subprocess.run(['aarch64-linux-gnu-ld', '-T', 'fixture.ld', '-o', 'fixture', 'fixture.o'], cwd=folder, check=True, capture_output=True)
        result = subprocess.run(['qemu-aarch64', str(folder / 'fixture')], cwd=folder, capture_output=True)
        if result.returncode:
            raise AssertionError(f'Classifier rejected case {len(cases) - result.returncode}: {result.stderr!r}')


class PdeStorageTests(unittest.TestCase):
    def test_permanent_configuration_is_exact_idempotent_and_preserves_cow_parent(self):
        import s10_pde_storage as storage
        self.assertTrue(hasattr(storage, 'configure'), 'Permanent PDE composition is absent')
        with tempfile.TemporaryDirectory(prefix='s10-pde-configure-') as temporary:
            root = Path(temporary)
            parent, system = root / 'parent', root / 'system'
            (parent / 'bin').mkdir(parents=True)
            (parent / 'etc').mkdir()
            vold = parent / 'bin/vold'
            vold.write_bytes((ROOT / 'out/inputs/oneui9-donor/tree/system/bin/vold').read_bytes())
            vold.chmod(0o755)
            os.setxattr(vold, 'user.pde-metadata', b'preserved')
            feature = parent / 'etc/floating_feature.xml'
            feature.write_text('<features>\n<SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_PERSONALIZED_DATA_CORE>FALSE</SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_PERSONALIZED_DATA_CORE>\n<OTHER>TRUE</OTHER>\n</features>\n')
            feature.chmod(0o640)
            shutil.copytree(parent, system, copy_function=os.link)
            original = {str(p.relative_to(parent)): (p.read_bytes(), p.stat().st_ino, p.stat().st_mode) for p in parent.rglob('*') if p.is_file()}
            result = storage.configure(system)
            self.assertEqual(storage.configure(system), result)
            self.assertEqual((system / 'bin/vold').stat().st_mode, vold.stat().st_mode)
            self.assertEqual(os.getxattr(system / 'bin/vold', 'user.pde-metadata'), b'preserved')
            self.assertEqual((system / 'etc/floating_feature.xml').stat().st_mode, feature.stat().st_mode)
            self.assertIn('>TRUE</SEC_FLOATING_FEATURE_FRAMEWORK_SUPPORT_PERSONALIZED_DATA_CORE>', (system / 'etc/floating_feature.xml').read_text())
            self.assertEqual(result['files']['bin/vold'], storage.OUTPUT_SHA256)
            self.assertEqual(original, {str(p.relative_to(parent)): (p.read_bytes(), p.stat().st_ino, p.stat().st_mode) for p in parent.rglob('*') if p.is_file()})
            (system / 'bin/vold').write_bytes(b'unknown')
            before = (system / 'etc/floating_feature.xml').read_bytes()
            with self.assertRaises(RuntimeError):
                storage.configure(system)
            self.assertEqual(before, (system / 'etc/floating_feature.xml').read_bytes())

    def test_configuration_gate_rejects_unknown_mixed_or_widened_contracts(self):
        import copy
        import s10_pde_storage as storage
        self.assertTrue(callable(getattr(storage, 'verify_configuration', None)))
        with tempfile.TemporaryDirectory(prefix='s10-pde-contract-') as temporary:
            system = Path(temporary)
            (system / 'bin').mkdir()
            (system / 'etc').mkdir()
            vold, floating = system / 'bin/vold', system / 'etc/floating_feature.xml'
            original = (ROOT / 'out/inputs/oneui9-donor/tree/system/bin/vold').read_bytes()
            vold.write_bytes(original)
            floating.write_text(f'<features><{storage.FEATURE}>FALSE</{storage.FEATURE}></features>\n')
            baseline = {'ce_vold_sha256': storage.INPUT_SHA256}
            storage.verify_configuration(system, baseline)
            record = storage.configure(system)
            metadata = {'ce_vold_sha256': storage.OUTPUT_SHA256, 's10_pde_storage': record}
            storage.verify_configuration(system, metadata)
            invalid = [baseline, {**metadata, 'ce_vold_sha256': storage.INPUT_SHA256},
                       {**baseline, 's10_pde_storage': {}}, {**metadata, 's10_pde_storage': None}]
            for field, value in (('storage_scope', record['storage_scope'] + ['/data/another/secret']),
                                 ('selinux_rules_added', True), ('original_sha256', '0' * 64)):
                forged = copy.deepcopy(metadata)
                forged['s10_pde_storage'][field] = value
                invalid.append(forged)
            for forged in invalid:
                with self.subTest(metadata=forged), self.assertRaises(RuntimeError):
                    storage.verify_configuration(system, forged)
            floating.write_text(f'<features><{storage.FEATURE}>FALSE</{storage.FEATURE}></features>\n')
            with self.assertRaises(RuntimeError):
                storage.verify_configuration(system, metadata)
            vold.write_bytes(b'unknown')
            with self.assertRaises(RuntimeError):
                storage.verify_configuration(system, baseline)

    def test_configuration_refuses_malformed_or_mixed_inputs_before_writing(self):
        import s10_pde_storage as storage
        original = (ROOT / 'out/inputs/oneui9-donor/tree/system/bin/vold').read_bytes()
        flag = f'<{storage.FEATURE}>FALSE</{storage.FEATURE}>'
        for feature in (f'<features><!--{flag}--></features>', f'<features>{flag}',
                        f'<features><!--{flag}--><{storage.FEATURE} mode="unknown">FALSE</{storage.FEATURE}></features>',
                        f'<features>{flag}<{storage.FEATURE}>MAYBE</{storage.FEATURE}></features>',
                        f'<features><{storage.FEATURE}>TRUE</{storage.FEATURE}></features>'):
            with self.subTest(feature=feature), tempfile.TemporaryDirectory() as temporary:
                system = Path(temporary)
                (system / 'bin').mkdir()
                (system / 'etc').mkdir()
                (system / 'bin/vold').write_bytes(original)
                (system / 'etc/floating_feature.xml').write_text(feature)
                with self.assertRaises(RuntimeError):
                    storage.configure(system)
                self.assertEqual((system / 'bin/vold').read_bytes(), original)
                self.assertEqual((system / 'etc/floating_feature.xml').read_text(), feature)

    def test_only_two_consented_owner_pde_secrets_use_tee_without_changing_other_paths(self):
        self.assertIsNotNone(importlib.util.find_spec('s10_pde_storage'), 'The scoped TEE classifier repair is missing')
        from s10_pde_storage import tee_storage_patch
        original = (ROOT / 'out/inputs/oneui9-donor/tree/system/bin/vold').read_bytes()
        run_classifier(original, 2)
        patched, metadata = tee_storage_patch(original)
        run_classifier(patched, 1)
        self.assertEqual(len(patched), len(original))
        allowed = set(range(0x5f170, 0x5f174)) | set(range(0x159700, 0x159900)) | set(range(0x108, 0x118))
        self.assertTrue({i for i, (a, b) in enumerate(zip(original, patched)) if a != b} <= allowed)
        self.assertEqual(metadata['storage_scope'], [PATH, KEEP_PATH])
        self.assertEqual(metadata['other_key_types_unchanged'], True)
        self.assertEqual(struct.unpack_from('<Q', patched, 0x108)[0], struct.unpack_from('<Q', patched, 0x110)[0])
        changed = bytearray(original)
        changed[0x5f174] ^= 1
        with self.assertRaises(RuntimeError):
            tee_storage_patch(bytes(changed))
        with self.assertRaises(RuntimeError):
            tee_storage_patch(patched)


if __name__ == '__main__':
    unittest.main()
