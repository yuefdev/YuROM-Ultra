Exynos 9820 firmware-backed CPU overclock experiment
===================================================

The default boot keeps the silicon's existing CAL maximum. No firmware PLL,
voltage, level-count or SRAM entry is rewritten. Clocks remain managed by
ACPM/HIU, cpufreq and the thermal/cooling drivers.

``/sys/power/exynos9820_oc/cpucl2_oc`` reports whether the selected M4 OPP
is present in both ECT and the firmware FVMap at the same level. The table
must be strictly descending and its level count must agree with CAL. The
stock ceiling must be 2730000 kHz. The existing target voltage must be at
least the stock ceiling's voltage and no greater than 1250000 uV for the
2912000 kHz target, or 1300000 uV for the 3016000 kHz target.
These consistency checks do not establish electrical stability.

Root can read ``/sys/power/exynos9820_oc/dvfs_tables`` to inspect CPU, GPU,
MIF and INT firmware rates and their baseline ASV voltages. Runtime percentage
voltage margins are separate and are not included in ``base_uv``.

MIF rows are diagnostic only: this interface does not create DRAM timings,
modify training data or enable a memory overclock. A working frequency and
voltage pair alone does not validate DRAM controller timing support.

If the report is ``available-disabled``, the experimental boot argument
``exynos9820_cpu_oc=1`` raises CAL's M4 maximum to the existing 2912000 kHz
level before HIU and cpufreq initialise. Without the argument the clock
limit is unchanged. Unsupported or inconsistent tables retain stock limits.
Other CPU clusters and the GPU are not overclocked by this argument.

``exynos9820_cpu_oc=2912000`` explicitly selects the first target;
``exynos9820_cpu_oc=3016000`` selects the higher experimental target.
The original ``=1`` retains its 2912000 kHz meaning, and ``=0`` disables OC.
Other values are rejected. Both targets must be firmware-provided levels,
not newly generated PLL settings. Their voltages remain the original
per-device ASV voltages. The 3016000 kHz level is at the 1300000 uV ceiling
on some devices and requires separate stability and thermal validation.

Some Samsung bootloaders replace the command line in the Android boot-image
header. On those devices, append the opt-in through the kernel's built-in
command line (``CONFIG_CMDLINE="exynos9820_cpu_oc=1"`` with
``CONFIG_CMDLINE_EXTEND=y``). Do not replace the bootloader's full command
line. A diagnostic build must retain the original configuration and omit
the opt-in argument.

Keep a known-working boot image and test the initial diagnostic image at
stock voltage. Confirm the resulting cpufreq table and measure hardware
cycles under load; a reported requested frequency is not proof of a PLL
change. Check sustained workload, CPU/GPU concurrency, idle and resume.
Repack the known-working boot image with the new kernel so its device-specific
ramdisk, DTB, command line and encryption configuration are preserved.

Additional cluster and HIU experiments
------------------------------------

``exynos9820_cluster_oc=1`` separately opts into pre-existing 2106000 kHz
LITTLE and 2400000 kHz MID levels. Their stock maxima must be 1950000 and
2314000 kHz respectively. The existing target ASV voltages must not exceed
1175000 and 1050000 uV. Both use the same ECT/FVMap consistency checks as
M4. ``/sys/power/exynos9820_oc/cluster_oc`` reports each decision.
The cpufreq driver only bypasses a DT maximum when it exactly matches that
cluster's verified stock ceiling and its OC decision was enabled. Different
DT limits and every default/disabled boot retain the original clamping.

The LITTLE step-wise ECT table can still impose a 1950000 kHz ceiling at
its first, 20 Celsius band. When LITTLE OC was fully validated and enabled,
only range zero with exactly that temperature and stock ceiling is changed
to 2106000 kHz. Other thermal zones, later ranges, temperature thresholds,
hysteresis and hotplug/shutdown parameters are preserved. A disabled or
inconsistent OC retains the complete original thermal table. Verify that
the first cooling state and actual hardware cycles change after boot;
the policy's advertised maximum alone is insufficient evidence.

Root can inspect ``/sys/devices/platform/exynos-hiu/hiu/power_budget``.
It reports the current firmware budget request, its DT stock value and
an upper bound no greater than ten per cent above stock (rounded down
and bounded by the eight-bit mailbox field). These units are firmware
defined, not watts. Writing a value in that range affects subsequent
normal HIU mailbox requests. The default is unchanged and reboot restores
it. Thermal governors, HIU power control, turbo control and their interrupts
remain enabled. This setting is experimental and requires PMU measurement;
a different budget request does not prove an achieved frequency increase.

Scheduler response tuning
-------------------------

Frequency-variant schedutil defaults still apply until the corresponding
``up_rate_limit_us`` or ``down_rate_limit_us`` sysfs attribute is written.
An explicit write opts that direction into a user override, so a subsequent
frequency-transition notification cannot silently replace it with the DT
table. The other direction continues to follow its table. Writing 4000 to
both attributes restores this device's original 4 ms timing. The override
is runtime-only; reboot restores the original table-driven behaviour.

GPU firmware-slot experiment
----------------------------

``exynos9820_gpu_oc=754000`` opts into an experimental in-place replacement
of the 702 MHz top slot. It requires the exact observed twelve-level,
one-PLL layout, an unused index zero containing PMS ``0x00740400``
(26 MHz * 116 / 4 = 754 MHz), and stock index one ``0x006c0400``
(702 MHz). Every original ECT/FVMap/parameter row must agree. Mismatches
leave the original layout untouched. No table is grown, and no new PLL
coefficient or higher voltage is written. The original top voltage is
reused; ASV stability at 754 MHz is not implied by the layout check.

The firmware SRAM top rate and PLL index, Linux shadow, vclk LUT, Mali
clock/QoS top rows and first 20 Celsius G3D cooling band are kept coherent.
Hot cooling bands and voltage-margin defaults remain unchanged. A separate
root-only ``gpu_oc`` status includes physical PLL-derived Hz, which must
be sampled while the GPU is actively rendering. An advertised 754 MHz
table alone is insufficient. This experiment replaces 702 MHz; 650 MHz
remains available as an immediate runtime fallback.

The root-only ``firmware_clocks`` and ``characterisation`` files report
the active firmware PLL slots, ECT DVFS/ASV limits and timing-table
shapes. ``13d60000.ufs/link_caps`` exposes cached host/device negotiation
without issuing live link commands. These diagnostic interfaces do not
change DRAM timings, UFS PHY clocks, gear negotiation or stored data.

Separate 806 MHz PLL experiment
------------------------------

``exynos9820_gpu_oc=806000`` additionally replaces unused slot zero's PMS
with ``0x007c0400`` (26 MHz * 124 / 4). It requires the same original SRAM
layout and validates both ECT and CAL PLL slot zero as 754 MHz, M=116,
P=4, S=0, K=0 before any write. Only M changes. SRAM PMS/rate/index writes
are read back together; failure restores all three fields. ECT PLL/DVFS,
CAL PLL, vclk and Mali copies are synchronised only after readback passes.
The original top voltage remains unchanged. Rates above 806 MHz are blocked.

On the tested SM-G973F, physical 806 MHz and shader integer results passed
180 seconds of GPU load and 120 seconds of combined load. One full AnTuTu
at normal CPU/GPU voltage completed at 931171. A CPU-minus-three-percent
attempt ended in an Android AppZygote/system_server watchdog restart;
this does not isolate an electrical or software root cause. Do not treat
that interrupted run as a completed benchmark or as stability proof.

RAM2400 and ECT export
---------------------

The exported device ECT has no ready MIF2400 OPP. Its highest main MIF PLL
is 4186 MHz; MIF2094 and MIF2093 reference the same PLL index. NEWTIME sets
describe different DRAM configurations, not extra validated clock OPPs.
No 2400 MHz DRAM timing/PHY/training transition is implemented here.

The legacy ECT binary export used the reserved mapping size, including an
unmapped guard page, causing a confirmed paging fault in memcpy. Export is
now bounded by the parsed header payload size and mapped extent. It uses
kernel_write with short-write/error handling and closes the file. The
46888-byte payload was exported on the device without a reboot.

Read-only ACPM metadata diagnostics
----------------------------------

The root-only platform ``firmware_layout`` attribute exposes the existing
framework/plugin metadata, using the observed 0x02039000/0x30000 SRAM
resource and 0x7000 initdata offset. Plugin count, alignment and mapping
bounds are checked. It does not export raw firmware memory. A previous
full-resource reader caused confirmed ITMON SLVERR/SError at 0x02039000;
that reader was removed. A valid ioremap does not prove hardware access.

The metadata-only diagnostic boot, reads and bounded memory integrity check
passed on SM-G973F, then the selected GPU806 v11 image was restored.

Firmware MIF transition evidence
--------------------------------

The live DVFS plugin4 is at local 0x1ec00, size 0xa400, version
342aeb3 honey.kim. It matches boot-LUN file offset 0x42800; callback
pointers and version distinguish the image from other embedded plugins.
The embedded ECT is byte-identical to the runtime export. MIF transition
0x22230 calls timing programming 0x25d6c; table selection is at 0x239a4.
PHY row frequency decoding is confirmed by its right shift of 20 at
0x23a66. All five PHY variants contain the stock 2093..421 MHz rows and
1066/533 MHz transition rows, with no 2400 MHz recipe. No RAM OC is enabled.

Selected DRAM timing snapshot
-----------------------------

The root-only binary ``firmware_timing`` attribute reads the matched
firmware's local 0x29c00..0x2abff data window using aligned readl operations.
Framework/plugin ABI guards, partial reads and mapping limits are checked;
the rejected resource prefix and executable firmware are excluded.
On SM-G973F, three captures were identical. The active DRAM selector is
0x30640400132, ECT main-map row10: DMC0xac2 and PHY0xb5 match stock ECT.
Only parameter0 of 0xda1 differs (0 to1). These captures do not establish
2400 MHz timing, MR settings, PHY calibration or training support.
