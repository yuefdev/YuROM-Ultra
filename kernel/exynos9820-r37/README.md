# Exynos 9820 Kernel Sources & Modifications (YuROM Ultra V35 R37 r10)

All six boot images shipped in **YuROM Ultra V35 R37** (`SM-G970F`, `SM-G973F`, `SM-G975F` — standard root-free and optional `KernelSU-Next 3.4.2`) are built from the GPLv2 Linux 4.14.356 kernel tree with the exact patches and defconfigs archived here.

## Base Repositories & Pinned Commits

- **Base Kernel Tree:** [ArtisanRomS10/android_kernel_samsung_exynos9820](https://github.com/ArtisanRomS10/android_kernel_samsung_exynos9820) (`main`), commit `a97afb2c431802523a89fb875a3faadb7dcaac26`
- **KernelSU-Next:** [KernelSU-Next/KernelSU-Next](https://github.com/KernelSU-Next/KernelSU-Next) `v3.4.2` (ABI 5), commit `465490a26667ba4cf00b3be975a7e28e53978829`
- **Compiler:** Android Clang `r547379` (`ARCH=arm64 LLVM=1 LLVM_IAS=1`)

## Contents of This Directory

| Path | Purpose |
| --- | --- |
| `0000-r37-base-kernel-modifications.patch` | Complete diff applied on top of `a97afb2c431802523a89fb875a3faadb7dcaac26` across OC/thermal/DVFS, touch/display, audio, UFS, and SELinux netlink xperm support |
| `extra/` | Additional Exynos 9820 OC budget documentation and headers (`Documentation/arm64/exynos9820-oc.rst`, `exynos9820-oc.h`, `exynos-hiu-budget.h`) |
| `0001-close_range-backport-4.14.patch` | Linux `close_range()` syscall backport (`__NR_close_range 436` native & compat) |
| `artisan-legacy-hooks-r8.patch` | Manual `vfs_statx` and `input_handle_event` hooks for KernelSU-Next `3.4.2` |
| `ksu-v342-abi5-backports.patch` | Kernel 4.14 ABI5 compatibility backports for KernelSU-Next `3.4.2` |
| `configs/std-*.config` & `configs/ksun-*.config` | Exact `.config` files used to build every shipping standard and KernelSU-Next boot image (`CONFIG_SECURITY_PERF_EVENTS_RESTRICT=y`, `# CONFIG_ONEUI7_WORKAROUND is not set`) |
| `KSU_SOURCE_README.md` | Build flags and environment summary (`KSU_VERSION_TAG_OVERRIDE=legacy-465490a2`, `KSU_MANAGER_PACKAGE=com.rifsxd.ksunext`) |
