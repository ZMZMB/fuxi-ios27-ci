/* Declarations of the modem-side firmware reader in FuxiModemFirmware.c.
 * The reader is shared by the modem probe (C++) and the firmware source (C).
 */
#ifndef FUXI_ADSP_FIRMWARE_H
#define FUXI_ADSP_FIRMWARE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

int fuxi_adsp_fw_ready(void);
int fuxi_adsp_fw_read_slot(const char *slot, const char *name, uint64_t *size, void **out, void **mdt, uint64_t *mdt_size);
int fuxi_adsp_fw_open(const char *path, void **handle, uint64_t *size);
int fuxi_adsp_fw_read(void *handle, uint64_t offset, void *to, size_t length);
int fuxi_adsp_fw_read_mdt(void *handle, uint64_t offset, void *to, size_t length);
uint64_t fuxi_adsp_fw_mdt_size(void *handle);
void fuxi_adsp_fw_close(void *handle);
int fuxi_adsp_fw_slot_info(const char *slot, uint32_t *lun, uint64_t *first, uint64_t *blocks);
int fuxi_adsp_fw_list_slot(const char *slot, const char *path, unsigned index, char *name, size_t name_length,
    uint64_t *size, int *is_directory);
int fuxi_adsp_fw_list(const char *path, unsigned index, char *name, size_t name_length, uint64_t *size,
    int *is_directory);
int fuxi_adsp_fw_read_file(const char *path, uint64_t *size, void **out);

#ifdef __cplusplus
}
#endif

#endif /* FUXI_ADSP_FIRMWARE_H */
