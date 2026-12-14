/* Fuxi's RSC layout selection. The DRV2 id register reads zero on this board,
 * so the major version is forced to 3 rather than letting zero pick the v2
 * layout with the TCS registers at the wrong offsets.
 */
#ifndef FUXI_RSC_LAYOUT_H
#define FUXI_RSC_LAYOUT_H

#include <stdint.h>
#include "QcomRpmh.h"

static inline uint32_t
fuxi_rsc_drv_id(uint32_t drv_id)
{
    uint32_t major = (drv_id >> 16) & 0xffu;
    return major != 0 ? major : 3u;
}

static inline QcomRscLayout
fuxi_rsc_layout(uint32_t drv_id)
{
    if (fuxi_rsc_drv_id(drv_id) >= 3u) {
        return (QcomRscLayout){672, 24, 0x04, 0x08, 0x20, 0x24, 0x28, 0x2c, 0x34, 0x38, 0x3c};
    }
    return (QcomRscLayout){672, 20, 0x04, 0x08, 0x10, 0x14, 0x18, 0x1c, 0x30, 0x34, 0x38};
}

#endif /* FUXI_RSC_LAYOUT_H */
