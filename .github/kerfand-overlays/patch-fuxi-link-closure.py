#!/usr/bin/env python3
"""Provide weak fallback storage/hooks for fuxi diagnostic link symbols.

Run #32 reached the final XNU link after archive-22.  The pinned Kerfand
GopFramebuffer/ArmCpu trees do not contain every fuxi probe definition that
ZMZMB/UniXNU-fuxi@e1df's package objects reference.  For a diagnostic boot
image, zero counters and failed/non-present optional hardware hooks are safer
than blocking the whole kernel link.

All definitions are weak: if a later real driver object supplies a strong
definition, the linker keeps that implementation and discards these fallbacks.
The block is appended to BootProcessProbe.c because that translation unit is
already force-linked by the stall diagnostic and Sheng source-storage build.
"""
from pathlib import Path
import sys

MARKER = "fuxi-ios27-weak-link-closure-24a446"

BLOCK = r'''

/* BEGIN fuxi-ios27-weak-link-closure-24a446
 * Diagnostic-only weak link closure for the iOS 27/Kerfand package line.
 * Arrays keep USB/HID probe writes backed by real storage.  Hardware hooks
 * report "not available"; they must not be interpreted as a DPU/USB/charger
 * feature implementation.  Strong upstream/fuxi definitions override these.
 */
__attribute__((weak)) uint64_t *volatile armcpu_blackbox;
__attribute__((weak)) volatile uint64_t armcpu_sample[8][16];

__attribute__((weak)) uint32_t fuxi_latch_count;
__attribute__((weak)) uint32_t fuxi_latch_us[256];
__attribute__((weak)) volatile uint32_t fuxi_phase_us = 3200;
__attribute__((weak)) volatile uint32_t fuxi_req630[256][7];
__attribute__((weak)) volatile uint32_t fuxi_req_enabled630;
__attribute__((weak)) volatile uint32_t fuxi_seq626;
__attribute__((weak)) volatile uint32_t fuxi_trace626[256][5];

__attribute__((weak)) volatile unsigned char native_legacy_cadence[2][1024];
__attribute__((weak)) volatile uint32_t native_legacy_cadence_n[2];
__attribute__((weak)) volatile uint32_t native_legacy_frame_info[8];
__attribute__((weak)) volatile uint32_t native_legacy_present_lead_us;

extern int native_dpu_ubwc_ready(void);
extern void native_dpu_set_scanout_slot(unsigned slot, uint64_t physical);
extern int native_dpu_retain_ubwc_companion(
    uint64_t anchor_pa, void **out_comp, uint32_t *out_total_bytes,
    uint32_t *out_pixel_offset, uint32_t *out_pixel_pitch,
    uint32_t *out_flag_pitch);
extern int native_dpu_ubwc_companion_matches(
    uint64_t anchor_pa, const void *comp_desc, int cur_active);
extern int native_external_display_active(void);

__attribute__((weak)) int native_dpu_ubwc_ready(void)
{
    return 0;
}

__attribute__((weak)) void native_dpu_set_scanout_slot(unsigned slot, uint64_t physical)
{
    (void)slot;
    (void)physical;
}

__attribute__((weak)) int native_dpu_retain_ubwc_companion(
    uint64_t anchor_pa, void **out_comp, uint32_t *out_total_bytes,
    uint32_t *out_pixel_offset, uint32_t *out_pixel_pitch,
    uint32_t *out_flag_pitch)
{
    (void)anchor_pa;
    if (out_comp) *out_comp = 0;
    if (out_total_bytes) *out_total_bytes = 0;
    if (out_pixel_offset) *out_pixel_offset = 0;
    if (out_pixel_pitch) *out_pixel_pitch = 0;
    if (out_flag_pitch) *out_flag_pitch = 0;
    return 0;
}

__attribute__((weak)) int native_dpu_ubwc_companion_matches(
    uint64_t anchor_pa, const void *comp_desc, int cur_active)
{
    (void)anchor_pa;
    (void)comp_desc;
    (void)cur_active;
    return 0;
}

__attribute__((weak)) int native_external_display_active(void)
{
    return 0;
}
/* END fuxi-ios27-weak-link-closure-24a446 */
'''

EXPECTED_DEFINITIONS = (
    "armcpu_blackbox",
    "armcpu_sample",
    "fuxi_latch_count",
    "fuxi_latch_us",
    "fuxi_phase_us",
    "fuxi_req630",
    "fuxi_req_enabled630",
    "fuxi_seq626",
    "fuxi_trace626",
    "native_legacy_cadence",
    "native_legacy_cadence_n",
    "native_legacy_frame_info",
    "native_legacy_present_lead_us",
    "native_dpu_ubwc_ready",
    "native_dpu_set_scanout_slot",
    "native_dpu_retain_ubwc_companion",
    "native_dpu_ubwc_companion_matches",
    "native_external_display_active",
)


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <BootProcessProbe.c>", file=sys.stderr)
        return 2

    path = Path(sys.argv[1])
    if not path.is_file():
        print(f"missing {path}", file=sys.stderr)
        return 1

    text = path.read_text(encoding="utf-8", errors="replace")
    if MARKER not in text:
        sample_weak_import = (
            "extern volatile uint64_t armcpu_sample[8][16] "
            "__attribute__((weak_import));"
        )
        sample_extern = "extern volatile uint64_t armcpu_sample[8][16];"
        if sample_weak_import in text:
            text = text.replace(sample_weak_import, sample_extern, 1)
        elif sample_extern not in text:
            print("armcpu_sample declaration anchor not found", file=sys.stderr)
            return 1

        if not text.endswith("\n"):
            text += "\n"
        text += BLOCK
        path.write_text(text, encoding="utf-8")
        print(f"installed fuxi weak link closure in {path}")
    else:
        print("fuxi weak link closure already present")

    final = path.read_text(encoding="utf-8", errors="replace")
    missing = [name for name in EXPECTED_DEFINITIONS if name not in final]
    if missing:
        print("link closure verification missing symbols: " + ", ".join(missing),
              file=sys.stderr)
        return 1
    if final.count(MARKER) != 2:
        print("link closure marker count is not exactly begin/end pair",
              file=sys.stderr)
        return 1

    print("fuxi weak link closure verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
