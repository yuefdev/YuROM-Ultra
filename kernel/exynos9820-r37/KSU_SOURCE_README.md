# KernelSU-Next 3.4.2 R37 r8 Boot Sources

- Base kernel: ArtisanKRNL 4.14.356 commit `a97afb2c431802523a89fb875a3faadb7dcaac26` + R37 shared modifications
- Backport patch: `0001-close_range-backport-4.14.patch` (syscalls `__NR_close_range` 436 native + 32-bit compat, `CLOSE_RANGE_UNSHARE`, `CLOSE_RANGE_CLOEXEC`)
- KernelSU-Next: commit `465490a26667ba4cf00b3be975a7e28e53978829` (v3.4.2, ABI 5) + `ksu-v342-abi5-backports.patch`
- Manual hooks: `artisan-legacy-hooks-r8.patch` (deduplicated `vfs_statx` and `input_handle_event` hooks; relative `drivers/kernelsu -> ../KernelSU-Next/kernel` symlink)
- All 6 R37 r8 boots (standard root-free + KSU-Next 3.4.2 x SM-G970F/SM-G973F/SM-G975F) enforce `CONFIG_SECURITY_PERF_EVENTS_RESTRICT=y`, `# CONFIG_ONEUI7_WORKAROUND is not set`, `netlink_xperm`, FBE v2 ramdisks, and SELinux Enforcing.
- Built with Android Clang r547379 (`ARCH=arm64 LLVM=1 LLVM_IAS=1 KSU_VERSION_TAG_OVERRIDE=legacy-465490a2 KSU_MANAGER_PACKAGE=com.rifsxd.ksunext`).
