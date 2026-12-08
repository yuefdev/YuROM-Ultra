// SPDX-License-Identifier: GPL-3.0-or-later
// Diagnostic only: the two consented owner PDE secrets use TEE, not StrongBox.
// Entry follows the original PACIASP; all nonmatching paths replay its prologue.
.text
.global pde_storage_tee
pde_storage_tee:
    ldrb w9, [x0]
    tbnz w9, #0, long_string
    ubfx x10, x9, #1, #7
    add x11, x0, #1
    b check_length
long_string:
    ldp x10, x11, [x0, #8]
check_length:
    cmp x10, #102
    b.ne original
    mov x9, x11
    adr x12, pde_path
    mov x13, #102
compare:
    ldrb w14, [x11], #1
    ldrb w15, [x12], #1
    cmp w14, w15
    b.ne check_keep
    subs x13, x13, #1
    b.ne compare
    b matched
check_keep:
    mov x11, x9
    adr x12, keep_path
    mov x13, #102
compare_keep:
    ldrb w14, [x11], #1
    ldrb w15, [x12], #1
    cmp w14, w15
    b.ne original
    subs x13, x13, #1
    b.ne compare_keep
matched:
    mov w0, #1
    autiasp
    ret
original:
    stp x29, x30, [sp, #-48]!
    b original_tail
pde_path:
    .ascii "/data/misc_ce/0/vold/user_keys/1b89aa98175dcb78d8c03fdda25f3b9682db9d114ff88c50bed8fdf954956bb9/secret"
keep_path:
    .ascii "/data/misc_ce/0/vold/user_keys/3b77744e68b154467252fed656476b729dd8a31f73a9bab91dc08f0912871804/secret"
