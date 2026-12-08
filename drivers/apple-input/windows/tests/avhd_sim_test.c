/*
 * Host simulation of the J613 AVHD driver (AppleMtpInput, AI_J613_AVHD).
 *
 * Builds the real device_avhd.c, transport_avhd.c, trackpad_pipeline.c and
 * vhf_*_avhd.c against the stand-in WDK headers in tests/host/, with a
 * register model that follows m1n1_windows/src/hv_dchid.c (avhd_hook,
 * vhid_kick; AVHD VERSION 2 with KBD_LEDS), and checks the whole path:
 * PnP/power callbacks -> readiness -> VHF creation (with back-off) ->
 * keyboard / LED / Precision Touchpad / mouse reports -> Dx quiesce ->
 * stale report discard at D0 -> device cleanup.
 */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

#include "apple_input_device.h"
#include "apple_input_avhd.h"
#include "apple_input_avhd_start.h"
#include "apple_mtp.h"

/* ---------------- m1n1 AVHD model ---------------- */

#define QCAP 16u

static UCHAR g_page[AI_AVHD_SIZE];
static struct {
    ULONG version;
    ULONG status, desc_sel, drops;
    BOOLEAN irq_pending;
    ULONG irq_acks;
    ULONG kbd_leds, led_writes;
    UCHAR kbd_desc[256]; ULONG kbd_desc_len;
    UCHAR mt_desc[16]; ULONG mt_desc_len;
    UCHAR dims[16];
    struct { UCHAR data[1024]; ULONG len, iface; } q[QCAP];
    ULONG head, count;
} m;

static void model_push(ULONG iface, const UCHAR *data, ULONG len)
{
    ULONG slot = (m.head + m.count) % QCAP;
    assert(m.count < QCAP);
    memcpy(m.q[slot].data, data, len);
    m.q[slot].len = len;
    m.q[slot].iface = iface;
    m.count++;
}

static ULONG window_word(const UCHAR *buf, ULONG len, ULONG off)
{
    ULONG v = 0;
    for (ULONG i = 0; i < 4; i++)
        if (off + i < len)
            v |= (ULONG)buf[off + i] << (8 * i);
    return v;
}

ULONG READ_REGISTER_ULONG(volatile ULONG *addr)
{
    ULONG off = (ULONG)((volatile UCHAR *)addr - g_page);
    assert(off < AI_AVHD_SIZE && (off & 3u) == 0);
    switch (off) {
    case AI_AVHD_MAGIC: return AI_AVHD_MAGIC_VALUE;
    case AI_AVHD_VERSION: return m.version;
    case AI_AVHD_STATUS: return m.status;
    case AI_AVHD_DESC_LEN: return m.desc_sel ? m.mt_desc_len : m.kbd_desc_len;
    case AI_AVHD_RX_LEN: return m.count ? m.q[m.head].len : 0;
    case AI_AVHD_RX_IFACE: return m.count ? m.q[m.head].iface : 0;
    case AI_AVHD_RX_DROPS: return m.drops;
    case AI_AVHD_KBD_LEDS: return m.version >= 2 ? m.kbd_leds : 0;
    default: break;
    }
    if (off >= AI_AVHD_DIMS && off < AI_AVHD_DIMS + 16u)
        return window_word(m.dims, 16, off - AI_AVHD_DIMS);
    if (off >= AI_AVHD_DESC && off < AI_AVHD_REPORT)
        return m.desc_sel ? window_word(m.mt_desc, m.mt_desc_len, off - AI_AVHD_DESC)
                          : window_word(m.kbd_desc, m.kbd_desc_len, off - AI_AVHD_DESC);
    if (off >= AI_AVHD_REPORT)
        return m.count ? window_word(m.q[m.head].data, m.q[m.head].len, off - AI_AVHD_REPORT) : 0;
    return 0;
}

void WRITE_REGISTER_ULONG(volatile ULONG *addr, ULONG value)
{
    ULONG off = (ULONG)((volatile UCHAR *)addr - g_page);
    assert(off < AI_AVHD_SIZE && (off & 3u) == 0);
    if (off == AI_AVHD_IRQ_ACK) {
        m.irq_pending = FALSE;
        m.irq_acks++;
    } else if (off == AI_AVHD_DESC_SEL) {
        m.desc_sel = value ? 1u : 0u;
    } else if (off == AI_AVHD_RX_POP && m.count) {
        m.head = (m.head + 1u) % QCAP;
        m.count--;
    } else if (off == AI_AVHD_KBD_LEDS) {
        /* a VERSION 1 m1n1 has no such register: the driver must not write it */
        assert(m.version >= 2);
        m.kbd_leds = value & 0x1fu;
        m.led_writes++;
    }
}

/* ---------------- WDK / VHF stand-ins ---------------- */

static AI_DEVICE_CONTEXT g_ctx;
static BOOLEAN g_timer_armed, g_work_queued;
static ULONG g_timer_ms;
static ULONGLONG g_now_us = 1000000;
static EVT_WDF_OBJECT_CONTEXT_CLEANUP *g_cleanup;
static BOOLEAN g_unmapped;

#define KBD 0
#define TP 1
static struct {
    int created, attempts, deletes, fail;
    VHF_CONFIG cfg;
    UCHAR desc[1024]; USHORT desc_len;
    UCHAR last[1024]; ULONG last_len;
    UCHAR log[64][64]; ULONG log_len[64];
    int submits;
} g_vhf[2];

AI_DEVICE_CONTEXT *AiGetDeviceContext(WDFOBJECT o) { (void)o; return &g_ctx; }
void RtlZeroMemory(void *p, size_t n) { memset(p, 0, n); }
void RtlCopyMemory(void *d, const void *s, size_t n) { memcpy(d, s, n); }
void RtlInitUnicodeString(PUNICODE_STRING u, PCWSTR s)
{
    u->Buffer = (wchar_t *)s;
    u->Length = u->MaximumLength = (USHORT)(wcslen(s) * sizeof(wchar_t));
}
LONG64 InterlockedIncrement64(volatile LONG64 *p) { return ++*p; }
LARGE_INTEGER KeQueryPerformanceCounter(LARGE_INTEGER *f)
{
    LARGE_INTEGER r;
    if (f) f->QuadPart = 1000000;
    r.QuadPart = (LONGLONG)g_now_us++;
    return r;
}
void KeInitializeSpinLock(KSPIN_LOCK *l) { *l = 0; }
void KeAcquireSpinLock(KSPIN_LOCK *l, KIRQL *i) { assert(*l == 0); *l = 1; *i = 0; }
void KeReleaseSpinLock(KSPIN_LOCK *l, KIRQL i) { assert(*l == 1); *l = 0; (void)i; }
/*
 * WDF deletes a device's child objects (wait locks, timer, interrupt) before
 * it calls the device's EvtCleanupCallback (EVT_WDF_OBJECT_CONTEXT_CLEANUP):
 * device_cleanup() marks them deleted, and any use of one then fails.
 */
static BOOLEAN g_children_deleted;
void WdfWaitLockAcquire(WDFWAITLOCK l, void *t) { (void)l; (void)t; assert(!g_children_deleted); }
void WdfWaitLockRelease(WDFWAITLOCK l) { (void)l; assert(!g_children_deleted); }
BOOLEAN WdfTimerStart(WDFTIMER t, LONGLONG d)
{
    (void)t;
    assert(!g_children_deleted);
    g_timer_armed = TRUE;
    g_timer_ms = (ULONG)(-d / 10000);
    return TRUE;
}
BOOLEAN WdfTimerStop(WDFTIMER t, BOOLEAN w) { (void)t; (void)w; assert(!g_children_deleted); g_timer_armed = FALSE; return TRUE; }
WDFOBJECT WdfTimerGetParentObject(WDFTIMER t) { (void)t; return NULL; }
WDFDEVICE WdfInterruptGetDevice(WDFINTERRUPT i) { (void)i; return NULL; }
BOOLEAN WdfInterruptQueueWorkItemForIsr(WDFINTERRUPT i) { (void)i; g_work_queued = TRUE; return TRUE; }
PDEVICE_OBJECT WdfDeviceWdmGetDeviceObject(WDFDEVICE d) { (void)d; return NULL; }

/* device_avhd.c */
void WDF_PNPPOWER_EVENT_CALLBACKS_INIT(WDF_PNPPOWER_EVENT_CALLBACKS *c) { memset(c, 0, sizeof(*c)); }
void WdfDeviceInitSetPnpPowerEventCallbacks(PWDFDEVICE_INIT i, WDF_PNPPOWER_EVENT_CALLBACKS *c) { (void)i; (void)c; }
void WDF_OBJECT_ATTRIBUTES_INIT(WDF_OBJECT_ATTRIBUTES *a) { memset(a, 0, sizeof(*a)); }
NTSTATUS WdfDeviceCreate(PWDFDEVICE_INIT *i, WDF_OBJECT_ATTRIBUTES *a, WDFDEVICE *d)
{
    (void)i;
    g_cleanup = a->EvtCleanupCallback;
    memset(&g_ctx, 0, sizeof(g_ctx));     /* WDF zeroes the context */
    *d = (WDFDEVICE)(uintptr_t)1;
    return STATUS_SUCCESS;
}
NTSTATUS WdfWaitLockCreate(WDF_OBJECT_ATTRIBUTES *a, WDFWAITLOCK *l) { (void)a; *l = (WDFWAITLOCK)1; return STATUS_SUCCESS; }
void WDF_TIMER_CONFIG_INIT(WDF_TIMER_CONFIG *c, EVT_WDF_TIMER *f) { (void)f; memset(c, 0, sizeof(*c)); }
NTSTATUS WdfTimerCreate(WDF_TIMER_CONFIG *c, WDF_OBJECT_ATTRIBUTES *a, WDFTIMER *t) { (void)c; (void)a; *t = (WDFTIMER)1; return STATUS_SUCCESS; }
void WDF_INTERRUPT_CONFIG_INIT(WDF_INTERRUPT_CONFIG *c, EVT_WDF_INTERRUPT_ISR *f, void *d) { (void)f; (void)d; memset(c, 0, sizeof(*c)); }
NTSTATUS WdfInterruptCreate(WDFDEVICE d, WDF_INTERRUPT_CONFIG *c, WDF_OBJECT_ATTRIBUTES *a, WDFINTERRUPT *i) { (void)d; (void)c; (void)a; *i = (WDFINTERRUPT)1; return STATUS_SUCCESS; }
/*
 * Registry: Services\AppleMtpInput\Parameters (read, g_params) and the
 * devnode's Device Parameters (written, g_written). The start record
 * (device_avhd.c) is covered by avhd_start_test.c.
 */
static struct { const wchar_t *name; ULONG value; } g_params[8];
static struct { wchar_t name[32]; ULONG value; } g_written[64];
static int g_written_count;
static BOOLEAN g_device_key;
NTSTATUS WdfDriverOpenParametersRegistryKey(WDFDRIVER d, ULONG m_, WDF_OBJECT_ATTRIBUTES *a, WDFKEY *k)
{
    (void)d; (void)m_; (void)a;
    *k = (WDFKEY)(uintptr_t)1;
    return STATUS_SUCCESS;
}
NTSTATUS WdfRegistryQueryULong(WDFKEY k, PUNICODE_STRING n, PULONG v)
{
    (void)k;
    for (size_t i = 0; i < sizeof(g_params) / sizeof(g_params[0]); i++) {
        if (g_params[i].name && !wcscmp(g_params[i].name, n->Buffer)) {
            *v = g_params[i].value;
            return STATUS_SUCCESS;
        }
    }
    return STATUS_NOT_SUPPORTED;     /* value absent */
}
void WdfRegistryClose(WDFKEY k) { (void)k; }
NTSTATUS WdfDeviceOpenRegistryKey(WDFDEVICE d, ULONG t, ULONG a, WDF_OBJECT_ATTRIBUTES *o, WDFKEY *k)
{
    (void)d; (void)t; (void)a; (void)o;
    if (!g_device_key)
        return STATUS_NOT_SUPPORTED;
    *k = (WDFKEY)(uintptr_t)2;
    return STATUS_SUCCESS;
}
static ULONG written(const wchar_t *name)
{
    for (int i = g_written_count - 1; i >= 0; i--)
        if (!wcscmp(g_written[i].name, name))
            return g_written[i].value;
    return 0xdeadbeefu;
}
WDFDRIVER WdfGetDriver(void) { return NULL; }
NTSTATUS WdfRegistryAssignULong(WDFKEY k, PUNICODE_STRING n, ULONG v)
{
    (void)k;
    if (g_written_count < 64) {
        wcsncpy(g_written[g_written_count].name, n->Buffer, 31);
        g_written[g_written_count].name[31] = 0;
        g_written[g_written_count++].value = v;
    }
    return STATUS_SUCCESS;
}
NTSTATUS WdfRegistryAssignValue(WDFKEY k, PUNICODE_STRING n, ULONG t, ULONG l, PVOID v) { (void)k; (void)n; (void)t; (void)l; (void)v; return STATUS_SUCCESS; }
static CM_PARTIAL_RESOURCE_DESCRIPTOR g_res[2];
ULONG WdfCmResourceListGetCount(WDFCMRESLIST l) { (void)l; return 2; }
PCM_PARTIAL_RESOURCE_DESCRIPTOR WdfCmResourceListGetDescriptor(WDFCMRESLIST l, ULONG i) { (void)l; return i < 2 ? &g_res[i] : NULL; }
PVOID MmMapIoSpaceEx(PHYSICAL_ADDRESS a, SIZE_T n, ULONG p) { (void)a; (void)n; (void)p; g_unmapped = FALSE; return g_page; }
void MmUnmapIoSpace(PVOID p, SIZE_T n) { assert(p == g_page); (void)n; g_unmapped = TRUE; }
NTSTATUS AiDiagnosticsInitialize(WDFDEVICE d, PAI_DEVICE_CONTEXT c) { (void)d; (void)c; return STATUS_SUCCESS; }

void VHF_CONFIG_INIT(VHF_CONFIG *c, PDEVICE_OBJECT d, USHORT len, PUCHAR desc)
{
    (void)d;
    memset(c, 0, sizeof(*c));
    /* stash the descriptor; VhfCreate decides which device it belongs to */
    memcpy(g_vhf[1].desc + 0, desc, len < sizeof(g_vhf[1].desc) ? len : sizeof(g_vhf[1].desc));
    memcpy(g_vhf[0].desc + 0, desc, len < sizeof(g_vhf[0].desc) ? len : sizeof(g_vhf[0].desc));
    g_vhf[0].desc_len = g_vhf[1].desc_len = len;
}
NTSTATUS VhfCreate(VHF_CONFIG *c, VHFHANDLE *h)
{
    /* the trackpad VHF registers feature callbacks, the keyboard does not */
    int idx = c->EvtVhfAsyncOperationGetFeature ? TP : KBD;
    g_vhf[idx].attempts++;
    if (g_vhf[idx].fail) {
        g_vhf[idx].fail--;
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    g_vhf[idx].created++;
    g_vhf[idx].cfg = *c;
    *h = (VHFHANDLE)(uintptr_t)(idx + 1);
    return STATUS_SUCCESS;
}
NTSTATUS VhfStart(VHFHANDLE h) { (void)h; return STATUS_SUCCESS; }
void VhfDelete(VHFHANDLE h, BOOLEAN w)
{
    int idx = (int)(uintptr_t)h - 1;
    assert(w);
    g_vhf[idx].deletes++;
}
NTSTATUS VhfReadReportSubmit(VHFHANDLE h, PHID_XFER_PACKET p)
{
    int idx = (int)(uintptr_t)h - 1;
    assert(g_vhf[idx].deletes < g_vhf[idx].created);
    memcpy(g_vhf[idx].last, p->reportBuffer, p->reportBufferLen);
    g_vhf[idx].last_len = p->reportBufferLen;
    if (g_vhf[idx].submits < 64) {
        memcpy(g_vhf[idx].log[g_vhf[idx].submits], p->reportBuffer,
               p->reportBufferLen < 64 ? p->reportBufferLen : 64);
        g_vhf[idx].log_len[g_vhf[idx].submits] = p->reportBufferLen;
    }
    g_vhf[idx].submits++;
    return STATUS_SUCCESS;
}
static NTSTATUS g_async_status;
NTSTATUS VhfAsyncOperationComplete(VHFOPERATIONHANDLE h, NTSTATUS s) { (void)h; g_async_status = s; return STATUS_SUCCESS; }
VOID AiDiagnosticsRecordDescriptor(PAI_DEVICE_CONTEXT c, const struct ai_descriptor_slot *d) { (void)c; (void)d; }
VOID AiDiagnosticsPublish(PAI_DEVICE_CONTEXT c) { (void)c; }

/* ---------------- driver event helpers ---------------- */

/* Device removal end: children deleted first, then the device's cleanup. */
static void device_cleanup(void)
{
    g_children_deleted = TRUE;
    g_cleanup(NULL);
    g_children_deleted = FALSE;
}

static void tick(void)
{
    assert(g_timer_armed);
    g_timer_armed = FALSE;
    g_now_us += (ULONGLONG)g_timer_ms * 1000u;
    AiTrackpadInitTimer(NULL);
}

static void irq(void)
{
    /* m1n1 vhid_kick: inject only when queue non-empty and not pending */
    if (m.irq_pending || !m.count)
        return;
    m.irq_pending = TRUE;
    g_work_queued = FALSE;
    assert(AiInputInterruptIsr(NULL, 0));
    assert(g_work_queued);
    AiTransportWorker(NULL, NULL);
}

static void set_feature(UCHAR id, UCHAR value)
{
    UCHAR buf[2] = {id, value};
    HID_XFER_PACKET packet = {buf, sizeof(buf), id};
    g_vhf[TP].cfg.EvtVhfAsyncOperationSetFeature(&g_ctx, NULL, NULL, &packet);
    assert(g_async_status == STATUS_SUCCESS);
}

static void write_leds(UCHAR leds)
{
    UCHAR buf[2] = {AI_AVHD_KBD_LED_REPORT_ID, leds};
    HID_XFER_PACKET packet = {buf, sizeof(buf), AI_AVHD_KBD_LED_REPORT_ID};
    assert(g_vhf[KBD].cfg.EvtVhfAsyncOperationWriteReport);
    g_vhf[KBD].cfg.EvtVhfAsyncOperationWriteReport(&g_ctx, NULL, NULL, &packet);
    assert(g_async_status == STATUS_SUCCESS);
}

struct finger { UCHAR id; int16_t x, y; USHORT major, minor; UCHAR type, hover; };

static void put16(UCHAR *p, int v) { p[0] = (UCHAR)v; p[1] = (UCHAR)((unsigned)v >> 8); }

static void touch_queue(const struct finger *f, UCHAR n, UCHAR button)
{
    UCHAR r[AI_MTP_HEADER_SIZE + AI_MTP_MAX_FINGERS * AI_MTP_FINGER_SIZE];
    ULONG len = AI_MTP_HEADER_SIZE + (ULONG)n * AI_MTP_FINGER_SIZE;

    memset(r, 0, sizeof(r));
    r[0] = AI_MTP_TRACKPAD_REPORT_ID;
    r[AI_MTP_NFINGERS_OFFSET] = n;
    r[AI_MTP_BUTTON_OFFSET] = button;
    for (UCHAR i = 0; i < n; i++) {
        UCHAR *b = r + AI_MTP_HEADER_SIZE + i * AI_MTP_FINGER_SIZE;
        b[AI_MTP_FINGER_ID] = f[i].id;
        b[AI_MTP_FINGER_HOVER] = f[i].hover ? f[i].hover : 4;
        b[AI_MTP_FINGER_TYPE] = f[i].type ? f[i].type : 2;
        put16(b + AI_MTP_FINGER_X, f[i].x);
        put16(b + AI_MTP_FINGER_Y, f[i].y);
        put16(b + AI_MTP_FINGER_TOUCH_MAJOR, f[i].major ? f[i].major : 300);
        put16(b + AI_MTP_FINGER_TOUCH_MINOR, f[i].minor ? f[i].minor : 250);
    }
    model_push(AI_AVHD_IFACE_TRACKPAD, r, len);
}

static void touch(const struct finger *f, UCHAR n, UCHAR button)
{
    touch_queue(f, n, button);
    irq();
}

/* PTP report 1: contact slot i -> flags (bit 0 Confidence, bit 1 Tip), id */
static UCHAR ptp_flags(const UCHAR *r, int i) { return r[1 + 6 * i]; }
static UCHAR ptp_id(const UCHAR *r, int i) { return r[2 + 6 * i]; }
static int ptp_x(const UCHAR *r, int i) { return r[3 + 6 * i] | (r[4 + 6 * i] << 8); }
static int ptp_y(const UCHAR *r, int i) { return r[5 + 6 * i] | (r[6 + 6 * i] << 8); }
#define PTP_COUNT(r) ((r)[33])
#define PTP_BUTTON(r) ((r)[34])

/* m1n1's guest keyboard descriptor (dchid_proto.c, AVHD VERSION 2). */
static const UCHAR kbd_desc[] = {
    0x05, 0x01, 0x09, 0x06, 0xa1, 0x01, 0x85, 0x01,
    0x05, 0x07, 0x19, 0xe0, 0x29, 0xe7, 0x15, 0x00, 0x25, 0x01,
    0x75, 0x01, 0x95, 0x08, 0x81, 0x02,
    0x75, 0x08, 0x95, 0x01, 0x81, 0x01,
    0x19, 0x00, 0x2a, 0xff, 0x00, 0x26, 0xff, 0x00, 0x95, 0x06, 0x81, 0x00,
    0x06, 0x00, 0xff, 0x09, 0x03, 0x95, 0x01, 0x81, 0x02,
    0x05, 0x08, 0x19, 0x01, 0x29, 0x05, 0x25, 0x01, 0x75, 0x01, 0x95, 0x05, 0x91, 0x02,
    0x95, 0x03, 0x91, 0x01,
    0xc0,
    0x05, 0x0c, 0x09, 0x01, 0xa1, 0x01, 0x85, 0x02,
    0x15, 0x00, 0x26, 0xff, 0x03, 0x19, 0x00, 0x2a, 0xff, 0x03,
    0x75, 0x10, 0x95, 0x02, 0x81, 0x00,
    0xc0,
};
/* J313 feature report 0xd9 body: 128.40 mm x 80.00 mm, x -3000..3200, y -1992..2100 */
static const UCHAR dims[16] = {
    0xc8, 0x32, 0x00, 0x00, 0x40, 0x1f, 0x00, 0x00,
    0x48, 0xf4, 0x30, 0xf8, 0x80, 0x0c, 0x34, 0x08,
};

static void model_reset(ULONG version)
{
    memset(&m, 0, sizeof(m));
    m.version = version;
    memcpy(m.kbd_desc, kbd_desc, sizeof(kbd_desc));
    m.kbd_desc_len = sizeof(kbd_desc);
    m.mt_desc[0] = 0x06; m.mt_desc_len = 4;
    memcpy(m.dims, dims, sizeof(dims));
}

/* PnP: AddDevice -> PrepareHardware -> D0Entry -> D0EntryPostInterruptsEnabled */
static void device_up(void)
{
    WDF_POWER_DEVICE_STATE d3 = 4;

    memset(g_vhf, 0, sizeof(g_vhf));
    assert(AppleInputCreateDevice(NULL, NULL) == STATUS_SUCCESS);
    assert(g_cleanup == AiAvhdEvtDeviceCleanup);
    memset(g_res, 0, sizeof(g_res));
    g_res[0].Type = CmResourceTypeMemory;
    g_res[0].u.Memory.Start.QuadPart = AI_AVHD_IPA;
    g_res[0].u.Memory.Length = AI_AVHD_SIZE;
    g_res[1].Type = CmResourceTypeInterrupt;
    assert(AppleInputEvtDevicePrepareHardware(NULL, (WDFCMRESLIST)(uintptr_t)1,
                                              (WDFCMRESLIST)(uintptr_t)2) == STATUS_SUCCESS);
    assert(g_ctx.AvhdRegisters == g_page);
    assert(AppleInputEvtDeviceD0Entry(NULL, d3) == STATUS_SUCCESS);
    assert(AppleInputEvtDeviceD0EntryPostInterruptsEnabled(NULL, d3) == STATUS_SUCCESS);
}

static void all_ready(void)
{
    m.status = AI_AVHD_STATUS_MTP_UP | AI_AVHD_STATUS_KEYBOARD |
               AI_AVHD_STATUS_TRACKPAD | AI_AVHD_STATUS_DIMS;
}

/* ------------------------------------------------------------------ */

static void test_publish_keyboard_and_leds(void)
{
    struct ai_hid_input_contract contract;

    model_reset(2);
    device_up();
    /* 1. m1n1 has nothing ready yet: nothing is published, fast poll. */
    m.status = AI_AVHD_STATUS_MTP_UP;
    assert(g_timer_armed && g_timer_ms == 100u && !g_vhf[KBD].attempts && !g_vhf[TP].attempts);
    tick();
    assert(!g_vhf[KBD].attempts);

    /* 2. keyboard ready -> keyboard VHF with the LED output report callback. */
    m.status |= AI_AVHD_STATUS_KEYBOARD;
    tick();
    assert(g_vhf[KBD].created == 1 && g_ctx.KeyboardVhfState == AiVhfRunning);
    assert(g_vhf[KBD].desc_len == sizeof(kbd_desc) && !memcmp(g_vhf[KBD].desc, kbd_desc, sizeof(kbd_desc)));
    assert(g_vhf[KBD].cfg.EvtVhfAsyncOperationWriteReport == AiKeyboardVhfWriteReport);
    assert(ai_hid_input_contract_parse(kbd_desc, sizeof(kbd_desc), &contract) == AI_OK);
    assert(contract.bytes_by_id[1] == 10 && contract.bytes_by_id[2] == 5);

    /* 3. key report: a short one is zero-padded to the descriptor's 10 bytes. */
    {
        static const UCHAR key_a[] = {0x01, 0x00, 0x00, 0x04, 0x00, 0x00, 0x00};
        model_push(AI_AVHD_IFACE_KEYBOARD, key_a, sizeof(key_a));
        irq();
        assert(g_vhf[KBD].submits == 1 && g_vhf[KBD].last_len == 10);
        assert(g_vhf[KBD].last[3] == 0x04 && g_vhf[KBD].last[9] == 0);
        assert(m.count == 0 && !m.irq_pending);
    }

    /* 4. Caps Lock: Windows writes output report 1 -> AVHD KBD_LEDS. */
    write_leds(0x02);
    assert(m.kbd_leds == 0x02 && m.led_writes == 2); /* D0 entry wrote the initial 0 */
    /* without the report ID byte too, upper bits masked */
    {
        UCHAR buf[1] = {0xe3};
        HID_XFER_PACKET packet = {buf, 1, 1};
        g_vhf[KBD].cfg.EvtVhfAsyncOperationWriteReport(&g_ctx, NULL, NULL, &packet);
        assert(g_async_status == STATUS_SUCCESS && m.kbd_leds == 0x03);
        packet.reportId = 2;
        g_vhf[KBD].cfg.EvtVhfAsyncOperationWriteReport(&g_ctx, NULL, NULL, &packet);
        assert(g_async_status == STATUS_NOT_SUPPORTED && m.kbd_leds == 0x03);
    }
    write_leds(0x02);

    /* 5. lost interrupt: the poll timer drains the queue and re-arms. */
    {
        int before = g_vhf[KBD].submits;
        static const UCHAR key_up[10] = {0x01};
        model_push(AI_AVHD_IFACE_KEYBOARD, key_up, sizeof(key_up));
        m.irq_pending = TRUE;          /* injected, but Windows never saw it */
        tick();
        assert(m.count == 0 && !m.irq_pending && g_vhf[KBD].submits == before + 1);
        assert(g_timer_armed);
    }
}

static void test_trackpad_and_power(void)
{
    struct ai_hid_input_contract contract;
    const UCHAR *r;

    /* continues from test_publish_keyboard_and_leds */
    m.status |= AI_AVHD_STATUS_TRACKPAD | AI_AVHD_STATUS_DIMS;
    tick();
    assert(g_ctx.TrackpadInit.phase == AI_TRACKPAD_INIT_READY);
    assert(g_vhf[TP].created == 1 && g_ctx.TrackpadVhfState == AiVhfRunning);
    /* descriptor v2: PTP report 1 (35 bytes) + mouse report 6 (6 bytes) */
    assert(g_vhf[TP].desc_len == AI_MTP_PTP_DESCRIPTOR_SIZE);
    assert(ai_hid_input_contract_parse(g_vhf[TP].desc, g_vhf[TP].desc_len, &contract) == AI_OK);
    assert(contract.bytes_by_id[AI_PTP_REPORT_INPUT] == AI_PTP_INPUT_REPORT_SIZE);
    assert(contract.bytes_by_id[AI_MTP_MOUSE_REPORT_ID] == AI_MTP_MOUSE_REPORT_SIZE);
    /* all ready: steady poll */
    tick();
    assert(g_timer_ms == 500u);

    /* ---- mouse collection until Windows sets input mode 3 ---- */
    {
        struct finger f1 = {1, 0, 0, 0, 0, 0, 0};
        struct finger two[2] = {{1, -500, 0, 0, 0, 0, 0}, {2, 500, 0, 0, 0, 0, 0}};
        int before = g_vhf[TP].submits;

        touch(&f1, 1, 0);                       /* first frame: no motion yet */
        assert(g_vhf[TP].submits == before);
        f1.x = 100;
        touch(&f1, 1, 0);
        r = g_vhf[TP].last;
        assert(g_vhf[TP].last_len == AI_MTP_MOUSE_REPORT_SIZE && r[0] == AI_MTP_MOUSE_REPORT_ID);
        assert((signed char)r[2] > 0 && r[3] == 0 && r[1] == 0);
        f1.y = 100;                             /* MTP y up = mouse y negative */
        touch(&f1, 1, 0);
        assert((signed char)g_vhf[TP].last[3] < 0 && g_vhf[TP].last[2] == 0);
        touch(&f1, 1, 1);                       /* click with one finger = left */
        assert(g_vhf[TP].last[1] == 1);
        touch(NULL, 0, 0);
        assert(g_vhf[TP].last[1] == 0);

        touch(two, 2, 0);
        two[0].y = two[1].y = 300;              /* two fingers up: content follows */
        touch(two, 2, 0);
        assert((signed char)g_vhf[TP].last[4] < 0);
        touch(two, 2, 1);                       /* click with two fingers = right */
        assert(g_vhf[TP].last[1] == 2);
        touch(two, 1, 1);                       /* button chosen at press holds */
        assert(g_vhf[TP].last[1] == 2);
        touch(NULL, 0, 0);
        assert(g_vhf[TP].last[1] == 0);
    }

    /* ---- input mode 3 while a finger is down: release, then wait for lift ---- */
    {
        struct finger f1 = {7, 0, 0, 0, 0, 0, 0};
        int before;

        touch(&f1, 1, 1);
        assert(g_vhf[TP].last[1] == 1);
        set_feature(AI_PTP_REPORT_INPUT_MODE, 3);
        assert(g_ctx.TrackpadVhf.Features.mode_change_pending);
        before = g_vhf[TP].submits;
        f1.x = 300;
        touch(&f1, 1, 1);
        /* mouse collection: everything up */
        assert(g_vhf[TP].submits == before + 1 && g_vhf[TP].last[0] == AI_MTP_MOUSE_REPORT_ID &&
               g_vhf[TP].last[1] == 0);
        f1.x = 600;
        touch(&f1, 1, 1);
        assert(g_vhf[TP].submits == before + 1);  /* nothing until all contacts up */
        touch(NULL, 0, 0);
        assert(g_ctx.TrackpadVhf.Features.input_mode == 3u);
        assert(g_ctx.TrackpadReportedMode == 3u);
        assert(g_vhf[TP].submits == before + 1);  /* empty frame: nothing to report */
    }

    /* ---- Precision Touchpad: confidence, ids, palm, suppression ---- */
    {
        struct finger f[6] = {
            {1, -1000, 0, 0, 0, 0, 0}, {2, 1000, 0, 0, 0, 0, 0},
        };

        touch(f, 1, 0);
        r = g_vhf[TP].last;
        assert(g_vhf[TP].last_len == AI_PTP_INPUT_REPORT_SIZE && r[0] == AI_PTP_REPORT_INPUT);
        assert(PTP_COUNT(r) == 1 && ptp_flags(r, 0) == 3u && ptp_id(r, 0) == 0);
        assert(ptp_x(r, 0) < 2048 && ptp_y(r, 0) > 1900 && ptp_y(r, 0) < 2200);

        touch(f, 2, 0);
        r = g_vhf[TP].last;
        assert(PTP_COUNT(r) == 2 && ptp_id(r, 0) == 0 && ptp_id(r, 1) == 1);
        assert(ptp_x(r, 0) < ptp_x(r, 1));

        /* fingers swap firmware slots order in the report: ids follow the contact */
        {
            struct finger swapped[2] = {f[1], f[0]};
            swapped[0].x += 40;
            touch(swapped, 2, 0);
            r = g_vhf[TP].last;
            assert(ptp_id(r, 0) == 0 && ptp_x(r, 0) < 2048);
            assert(ptp_id(r, 1) == 1 && ptp_x(r, 1) > 2048);
        }

        /* first finger lifts: reported once with Tip clear, the second keeps id 1 */
        touch(&f[1], 1, 0);
        r = g_vhf[TP].last;
        assert(PTP_COUNT(r) == 2);
        assert(ptp_id(r, 0) == 0 && ptp_flags(r, 0) == 1u);   /* confident, tip up */
        assert(ptp_id(r, 1) == 1 && ptp_flags(r, 1) == 3u);
        touch(&f[1], 1, 0);
        assert(PTP_COUNT(g_vhf[TP].last) == 1 && ptp_id(g_vhf[TP].last, 0) == 1);

        /* a palm (large touch) has Confidence clear for its whole lifetime */
        f[0].major = 1200;
        f[0].minor = 900;
        f[0].x = -2000;
        f[0].id = 3;
        touch(f, 2, 0);
        r = g_vhf[TP].last;
        assert(PTP_COUNT(r) == 2 && ptp_id(r, 0) == 0 && ptp_flags(r, 0) == 2u);
        assert(g_ctx.Diagnostics.TrackpadActiveCount == 2 && g_ctx.Diagnostics.TrackpadAdmittedCount == 1);
        f[0].major = 300;
        f[0].minor = 250;
        touch(f, 2, 0);
        assert(ptp_flags(g_vhf[TP].last, 0) == 2u);           /* sticky */
        f[0].type = AI_MTP_CONTACT_TYPE_PALM;                 /* firmware palm type */
        touch(f, 2, 0);
        assert(ptp_flags(g_vhf[TP].last, 0) == 2u);

        /* hovering contacts are not touches (hid-magicmouse TOUCH_DOWN..LIFTING) */
        f[0].hover = 1;
        touch(f, 2, 0);
        r = g_vhf[TP].last;
        assert(PTP_COUNT(r) == 2 && ptp_flags(r, 0) == 0u && ptp_flags(r, 1) == 3u);
        touch(NULL, 0, 0);

        /* six fingers: five reported, the sixth suppressed for its lifetime */
        for (int i = 0; i < 6; i++) {
            f[i].id = (UCHAR)(10 + i);
            f[i].x = (int16_t)(-2500 + 1000 * i);
            f[i].y = 0;
            f[i].major = 300;
            f[i].minor = 250;
            f[i].type = 2;
            f[i].hover = 4;
        }
        touch(f, 6, 0);
        r = g_vhf[TP].last;
        assert(PTP_COUNT(r) == 5 && g_ctx.Diagnostics.TrackpadSuppressedCount == 1);
        for (int i = 0; i < 5; i++)
            assert(ptp_id(r, i) == i && ptp_flags(r, i) == 3u);
        /* one admitted finger lifts: the suppressed one does not take its id */
        touch(f + 1, 5, 0);
        touch(f + 1, 5, 0);
        r = g_vhf[TP].last;
        assert(PTP_COUNT(r) == 4 && g_ctx.Diagnostics.TrackpadSuppressedCount == 1);
        touch(NULL, 0, 0);

        /* repeated empty frames are reported once */
        {
            int before = g_vhf[TP].submits;
            touch(NULL, 0, 0);
            touch(NULL, 0, 0);
            assert(g_vhf[TP].submits == before);
        }

        /* selective reporting: button only */
        set_feature(AI_PTP_REPORT_SELECTIVE, 2);
        touch(f, 1, 1);
        r = g_vhf[TP].last;
        assert(PTP_COUNT(r) == 0 && PTP_BUTTON(r) == 1);
        touch(NULL, 0, 0);
        set_feature(AI_PTP_REPORT_SELECTIVE, 3);
    }

    /* ---- Dx with a key and a finger down: everything reported up, VHFs stay ---- */
    {
        static const UCHAR key_b[10] = {0x01, 0x02, 0x00, 0x05};
        struct finger f1 = {1, 0, 0, 0, 0, 0, 0};
        int kbd_before, tp_before;
        WDF_POWER_DEVICE_STATE d3 = 4;

        model_push(AI_AVHD_IFACE_KEYBOARD, key_b, sizeof(key_b));
        irq();
        touch(&f1, 1, 1);
        assert(PTP_COUNT(g_vhf[TP].last) == 1 && PTP_BUTTON(g_vhf[TP].last) == 1);
        kbd_before = g_vhf[KBD].submits;
        tp_before = g_vhf[TP].submits;
        assert(AppleInputEvtDeviceD0ExitPreInterruptsDisabled(NULL, d3) == STATUS_SUCCESS);
        assert(!g_timer_armed);
        assert(g_vhf[KBD].deletes == 0 && g_vhf[TP].deletes == 0);
        assert(g_ctx.KeyboardVhfState == AiVhfRunning && g_ctx.TrackpadVhfState == AiVhfRunning);
        /* touchpad: contact 0 tip up, button up */
        assert(g_vhf[TP].submits == tp_before + 1);
        r = g_vhf[TP].last;
        assert(PTP_COUNT(r) == 1 && ptp_flags(r, 0) == 1u && PTP_BUTTON(r) == 0);
        /* keyboard: report 1 and report 2 all zero */
        assert(g_vhf[KBD].submits == kbd_before + 2);
        assert(g_vhf[KBD].log_len[kbd_before] == 10 && g_vhf[KBD].log[kbd_before][0] == 1);
        for (int i = 1; i < 10; i++)
            assert(g_vhf[KBD].log[kbd_before][i] == 0);
        assert(g_vhf[KBD].log_len[kbd_before + 1] == 5 && g_vhf[KBD].log[kbd_before + 1][0] == 2);

        /* LED change while asleep: kept, not written to the page */
        {
            ULONG writes = m.led_writes;
            write_leds(0x00);
            assert(m.led_writes == writes);
        }

        /* reports m1n1 queued while Windows slept are discarded at D0 */
        model_push(AI_AVHD_IFACE_KEYBOARD, key_b, sizeof(key_b));
        touch_queue(&f1, 1, 1);     /* no interrupt handling: device in Dx */
        m.irq_pending = FALSE;
        assert(m.count == 2);
        m.kbd_leds = 0x1f;          /* e.g. m1n1 restarted its own state */
        kbd_before = g_vhf[KBD].submits;
        tp_before = g_vhf[TP].submits;
        assert(AppleInputEvtDeviceD0Entry(NULL, d3) == STATUS_SUCCESS);
        assert(AppleInputEvtDeviceD0EntryPostInterruptsEnabled(NULL, d3) == STATUS_SUCCESS);
        assert(m.count == 0 && g_ctx.StaleReportsDiscarded == 2);
        assert(g_vhf[KBD].submits == kbd_before && g_vhf[TP].submits == tp_before);
        assert(m.kbd_leds == 0x00);             /* the LED state Windows last set */
        /* diagnostics still describe the kept keyboard descriptor */
        assert(g_ctx.Diagnostics.KeyboardContractValid);
        /* same VHF devices, Windows' input mode kept */
        assert(g_vhf[KBD].created == 1 && g_vhf[TP].created == 1);
        tick();
        assert(g_ctx.TrackpadInit.phase == AI_TRACKPAD_INIT_READY);
        assert(g_ctx.TrackpadVhf.Features.input_mode == 3u);
        touch(&f1, 1, 0);
        r = g_vhf[TP].last;
        assert(g_vhf[TP].submits == tp_before + 1 && PTP_COUNT(r) == 1 && ptp_flags(r, 0) == 3u);
        touch(NULL, 0, 0);
        model_push(AI_AVHD_IFACE_KEYBOARD, key_b, sizeof(key_b));
        irq();
        assert(g_vhf[KBD].submits == kbd_before + 1 && g_vhf[KBD].last[3] == 0x05);
    }

    /* ---- remove: D0Exit, ReleaseHardware, then cleanup deletes the VHFs ---- */
    {
        WDF_POWER_DEVICE_STATE d3 = 4;
        assert(AppleInputEvtDeviceD0ExitPreInterruptsDisabled(NULL, d3) == STATUS_SUCCESS);
        assert(AppleInputEvtDeviceReleaseHardware(NULL, NULL) == STATUS_SUCCESS);
        assert(g_unmapped && g_ctx.AvhdRegisters == NULL);
        write_leds(0x02);                        /* must not touch the unmapped page */
        assert(g_vhf[KBD].deletes == 0 && g_vhf[TP].deletes == 0);
        device_cleanup();
        assert(g_vhf[KBD].deletes == 1 && g_vhf[TP].deletes == 1);
        assert(g_ctx.KeyboardVhfState == AiVhfAbsent && g_ctx.TrackpadVhfState == AiVhfAbsent);
    }
}

static void test_bad_reports(void)
{
    struct finger f1 = {1, 0, 0, 0, 0, 0, 0};

    model_reset(2);
    device_up();
    all_ready();
    tick();
    assert(g_ctx.TrackpadVhfState == AiVhfRunning && g_ctx.KeyboardVhfState == AiVhfRunning);
    /* non-touch multi-touch report, a frame with a wrong length, oversize garbage */
    {
        static const UCHAR status_report[] = {0x80, 0x01};
        UCHAR bad[AI_MTP_HEADER_SIZE + 31];
        int before = g_vhf[TP].submits;

        memset(bad, 0, sizeof(bad));
        bad[0] = AI_MTP_TRACKPAD_REPORT_ID;
        bad[AI_MTP_NFINGERS_OFFSET] = 1;
        model_push(AI_AVHD_IFACE_TRACKPAD, status_report, sizeof(status_report));
        model_push(AI_AVHD_IFACE_TRACKPAD, bad, sizeof(bad));
        model_push(AI_AVHD_IFACE_KEYBOARD, bad, 4);
        m.q[(m.head + m.count - 1u) % QCAP].len = 4000;   /* exceeds the report window */
        irq();
        assert(m.count == 0 && g_vhf[TP].submits == before);
        assert(g_ctx.Diagnostics.PacketCrcFailureCount == 1);
        assert(g_ctx.Diagnostics.TrackpadReportRejectedCount == 1);
    }
    touch(&f1, 1, 0);       /* mouse mode: first frame, no motion */
    device_cleanup();
}

static void test_vhf_backoff_and_version1(void)
{
    ULONGLONG start;
    int attempts_at_giveup;

    /* VERSION 1 m1n1: no LED register writes at all (asserted in the model). */
    model_reset(1);
    g_vhf[TP].fail = 1000;
    device_up();
    g_vhf[TP].fail = 1000;
    all_ready();
    start = g_now_us;
    tick();
    assert(g_ctx.KeyboardVhfState == AiVhfRunning);
    assert(g_vhf[TP].attempts == 1 && g_ctx.TrackpadVhfState != AiVhfRunning);
    write_leds(0x02);
    assert(m.led_writes == 0 && g_ctx.KeyboardLeds == 0x02);

    /* retries at growing intervals, then gives up until the next D0 entry */
    for (int i = 0; i < 400 && !g_ctx.TrackpadPublicationFailed; i++)
        tick();
    assert(g_ctx.TrackpadPublicationFailed);
    attempts_at_giveup = g_vhf[TP].attempts;
    assert(attempts_at_giveup == (int)AI_AVHD_VHF_MAX_ATTEMPTS);
    /* 100+200+400+800+1600+3200+5000 ms of back-off before the 8th attempt */
    assert(g_now_us - start >= 11300000ull && g_now_us - start < 13000000ull);
    for (int i = 0; i < 100; i++)
        tick();
    assert(g_vhf[TP].attempts == attempts_at_giveup);
    assert(g_timer_ms == 500u);   /* settled: steady poll */

    /* D0 re-entry: one more round */
    {
        WDF_POWER_DEVICE_STATE d3 = 4;
        g_vhf[TP].fail = 0;
        assert(AppleInputEvtDeviceD0ExitPreInterruptsDisabled(NULL, d3) == STATUS_SUCCESS);
        assert(AppleInputEvtDeviceD0EntryPostInterruptsEnabled(NULL, d3) == STATUS_SUCCESS);
        tick();
        assert(g_ctx.TrackpadVhfState == AiVhfRunning && g_vhf[TP].created == 1);
    }
    device_cleanup();

    /* Nothing ever becomes ready: fast polling stops after the startup window. */
    model_reset(2);
    device_up();
    m.status = AI_AVHD_STATUS_MTP_UP;
    start = g_now_us;
    while (g_now_us - start < (ULONGLONG)AI_AVHD_STARTUP_WINDOW_MS * 1000u)
        tick();
    tick();
    assert(g_timer_ms == 500u);
    device_cleanup();
}

/* Input mode switches around a held button and around Dx. */
static void test_mode_switch_edges(void)
{
    struct finger f1 = {1, 0, 0, 0, 0, 0, 0};
    WDF_POWER_DEVICE_STATE d3 = 4;
    int before;

    model_reset(2);
    device_up();
    all_ready();
    tick();
    assert(g_ctx.TrackpadVhfState == AiVhfRunning);

    /*
     * 1. Mouse mode, the button held with nothing on the surface, then
     *    Windows sets mode 3: the switch is immediate (no contacts), and the
     *    mouse button must be reported up before the touchpad takes over.
     */
    touch(NULL, 0, 1);
    assert(g_vhf[TP].last[0] == AI_MTP_MOUSE_REPORT_ID && g_vhf[TP].last[1] == 1);
    set_feature(AI_PTP_REPORT_INPUT_MODE, 3);
    assert(!g_ctx.TrackpadVhf.Features.mode_change_pending);
    before = g_vhf[TP].submits;
    touch(NULL, 0, 0);
    assert(g_vhf[TP].submits == before + 1);
    assert(g_vhf[TP].last_len == AI_MTP_MOUSE_REPORT_SIZE &&
           g_vhf[TP].last[0] == AI_MTP_MOUSE_REPORT_ID && g_vhf[TP].last[1] == 0);
    assert(g_ctx.TrackpadReportedMode == 3u);

    /* 2. the same the other way: touchpad button held, Windows sets mode 0 */
    touch(NULL, 0, 1);
    assert(g_vhf[TP].last[0] == AI_PTP_REPORT_INPUT && PTP_BUTTON(g_vhf[TP].last) == 1);
    set_feature(AI_PTP_REPORT_INPUT_MODE, 0);
    before = g_vhf[TP].submits;
    touch(NULL, 0, 0);
    assert(g_vhf[TP].submits == before + 1);
    assert(g_vhf[TP].last[0] == AI_PTP_REPORT_INPUT && PTP_BUTTON(g_vhf[TP].last) == 0 &&
           PTP_COUNT(g_vhf[TP].last) == 0);
    assert(g_ctx.TrackpadReportedMode == 0u);

    /*
     * 3. Mode 3 set while a finger is down (pending), the device sleeps with
     *    the finger down and wakes with it lifted: the first touch after D0
     *    must reach Windows through the new collection, not wait for a lift.
     */
    touch(&f1, 1, 0);
    set_feature(AI_PTP_REPORT_INPUT_MODE, 3);
    assert(g_ctx.TrackpadVhf.Features.mode_change_pending);
    touch(&f1, 1, 0);                  /* old collection: everything up */
    assert(AppleInputEvtDeviceD0ExitPreInterruptsDisabled(NULL, d3) == STATUS_SUCCESS);
    assert(AppleInputEvtDeviceD0Entry(NULL, d3) == STATUS_SUCCESS);
    assert(AppleInputEvtDeviceD0EntryPostInterruptsEnabled(NULL, d3) == STATUS_SUCCESS);
    tick();
    before = g_vhf[TP].submits;
    touch(&f1, 1, 0);
    assert(g_vhf[TP].submits == before + 1);
    assert(g_vhf[TP].last[0] == AI_PTP_REPORT_INPUT && PTP_COUNT(g_vhf[TP].last) == 1 &&
           ptp_flags(g_vhf[TP].last, 0) == 3u);
    touch(NULL, 0, 0);

    /*
     * 4. Mode 0 set while finger A is down (pending); in the frame that
     *    applies it A has moved and B has touched down. The touchpad
     *    collection must lift exactly what Windows has down: A at the
     *    position Windows last saw, and nothing for B (Windows never saw B,
     *    and a lift for an unknown contact is invalid).
     */
    {
        struct finger a = {1, -1000, 500, 0, 0, 0, 0};
        struct finger ab[2] = {{1, 1500, -800, 0, 0, 0, 0}, {2, 0, 0, 0, 0, 0, 0}};
        UCHAR seen[AI_PTP_INPUT_REPORT_SIZE];

        touch(&a, 1, 0);
        assert(g_vhf[TP].last[0] == AI_PTP_REPORT_INPUT && PTP_COUNT(g_vhf[TP].last) == 1 &&
               (ptp_flags(g_vhf[TP].last, 0) & 2u));
        memcpy(seen, g_vhf[TP].last, sizeof(seen));
        set_feature(AI_PTP_REPORT_INPUT_MODE, 0);
        assert(g_ctx.TrackpadVhf.Features.mode_change_pending);
        before = g_vhf[TP].submits;
        touch(ab, 2, 0);
        assert(g_vhf[TP].submits == before + 1);
        assert(g_vhf[TP].last[0] == AI_PTP_REPORT_INPUT && PTP_COUNT(g_vhf[TP].last) == 1);
        assert(ptp_id(g_vhf[TP].last, 0) == ptp_id(seen, 0));
        assert(!(ptp_flags(g_vhf[TP].last, 0) & 2u));
        assert(ptp_x(g_vhf[TP].last, 0) == ptp_x(seen, 0) &&
               ptp_y(g_vhf[TP].last, 0) == ptp_y(seen, 0));
        assert(PTP_BUTTON(g_vhf[TP].last) == 0);
        touch(NULL, 0, 0);
        assert(g_ctx.TrackpadReportedMode == 0u);

        /*
         * 5. Back to mode 3 while A is down (pending, mouse mode). C touches
         *    down while the switch waits and is never reported; when all lift
         *    and the switch takes effect, the touchpad must not report a
         *    lift of C (or of anything else).
         */
        touch(&a, 1, 0);
        set_feature(AI_PTP_REPORT_INPUT_MODE, 3);
        assert(g_ctx.TrackpadVhf.Features.mode_change_pending);
        touch(&a, 1, 0);              /* release in the mouse collection */
        {
            struct finger ac[2] = {a, {3, 2500, -1500, 0, 0, 0, 0}};

            touch(ac, 2, 0);          /* C touches down, still pending */
            touch(&ac[1], 1, 0);      /* A lifts, C down, still pending */
        }
        before = g_vhf[TP].submits;
        touch(NULL, 0, 0);            /* all up: mode 3 takes effect */
        assert(g_ctx.TrackpadReportedMode == 3u);
        assert(g_vhf[TP].submits == before ||
               (g_vhf[TP].last[0] == AI_PTP_REPORT_INPUT && PTP_COUNT(g_vhf[TP].last) == 0));
        touch(&a, 1, 0);              /* a new touch is reported normally */
        assert(g_vhf[TP].last[0] == AI_PTP_REPORT_INPUT && PTP_COUNT(g_vhf[TP].last) == 1 &&
               ptp_flags(g_vhf[TP].last, 0) == 3u);
        touch(NULL, 0, 0);
    }
    device_cleanup();
}

/* No interrupt resource (AI_AVHD_START_FLAG_NO_INTERRUPT) and TransportOnly. */
static void test_no_interrupt_and_transport_only(void)
{
    model_reset(2);
    device_up();
    AiTransportStop(&g_ctx);
    /* fast polling drains input with no ISR at all */
    g_ctx.AvhdStartFlags = AI_AVHD_START_FLAG_NO_INTERRUPT;
    m.status = AI_AVHD_STATUS_MTP_UP | AI_AVHD_STATUS_KEYBOARD;
    assert(AiTransportStart(&g_ctx) == STATUS_SUCCESS);
    assert(g_timer_ms == 8u);
    tick();
    tick();
    assert(g_ctx.KeyboardVhfState == AiVhfRunning && g_timer_ms == 8u);
    {
        int before = g_vhf[KBD].submits;
        static const UCHAR key_b[10] = {0x01, 0x00, 0x00, 0x05};
        model_push(AI_AVHD_IFACE_KEYBOARD, key_b, sizeof(key_b));
        tick();
        assert(m.count == 0 && g_vhf[KBD].submits == before + 1);
    }
    AiTransportStop(&g_ctx);
    assert(!g_timer_armed);
    g_ctx.AvhdStartFlags = 0;
    device_cleanup();

    /* TransportOnly publishes nothing and settles to the steady poll */
    model_reset(2);
    device_up();
    AiTransportStop(&g_ctx);
    g_ctx.TransportOnly = TRUE;
    m.status = AI_AVHD_STATUS_MTP_UP | AI_AVHD_STATUS_KEYBOARD;
    assert(AiTransportStart(&g_ctx) == STATUS_SUCCESS);
    tick();
    assert(g_timer_ms == 500u);
    assert(g_ctx.KeyboardVhfState == AiVhfAbsent && !g_vhf[KBD].attempts);
    AiTransportStop(&g_ctx);
    g_ctx.TransportOnly = FALSE;
    device_cleanup();
}

/*
 * Optional palm rules from the Parameters key (PalmTypingDelayMs,
 * PalmEdgeZonePercent, PalmClickSuppression): off without them (every test
 * above), on here; counters land in Device Parameters at D0 exit.
 */
static void test_palm_options(void)
{
    struct finger f1 = {1, 100, 0, 0, 0, 0, 0};
    struct finger palm = {2, 1000, -1500, 900, 900, 0, 0};
    static const UCHAR key_a[10] = {0x01, 0x00, 0x00, 0x04};
    static const UCHAR key_up[10] = {0x01};
    WDF_POWER_DEVICE_STATE d3 = 4;
    const UCHAR *r = g_vhf[TP].last;

    g_params[0].name = L"PalmTypingDelayMs";
    g_params[0].value = 300;
    g_params[1].name = L"PalmEdgeZonePercent";
    g_params[1].value = 99;                 /* above 35: ignored, stays 0 */
    g_params[2].name = L"PalmClickSuppression";
    g_params[2].value = 1;
    model_reset(2);
    device_up();
    assert(g_ctx.PalmOptions.typing_delay_ms == 300 && g_ctx.PalmOptions.edge_zone_percent == 0 &&
           g_ctx.PalmOptions.suppress_palm_click);
    all_ready();
    tick();
    assert(g_ctx.TrackpadVhfState == AiVhfRunning && g_ctx.MtpTracker.options.typing_delay_ms == 300);
    set_feature(AI_PTP_REPORT_INPUT_MODE, 3);

    /* a key press, then a touch 10 ms later: Tip without Confidence */
    model_push(AI_AVHD_IFACE_KEYBOARD, key_a, sizeof(key_a));
    irq();
    g_now_us += 10000;
    touch(&f1, 1, 0);
    assert(r[0] == AI_PTP_REPORT_INPUT && PTP_COUNT(r) == 1 && ptp_flags(r, 0) == 2);
    touch(NULL, 0, 0);
    /* the key is still down (no new press): a touch 400 ms later points */
    model_push(AI_AVHD_IFACE_KEYBOARD, key_a, sizeof(key_a));
    irq();
    g_now_us += 400000;
    touch(&f1, 1, 0);
    assert(PTP_COUNT(r) == 1 && ptp_flags(r, 0) == 3);
    touch(NULL, 0, 0);
    model_push(AI_AVHD_IFACE_KEYBOARD, key_up, sizeof(key_up));
    irq();
    /* a click with only a palm down is held back */
    touch(&palm, 1, 0);
    touch(&palm, 1, 1);
    assert(PTP_COUNT(r) == 1 && ptp_flags(r, 0) == 2 && PTP_BUTTON(r) == 0);
    touch(&palm, 1, 0);
    touch(NULL, 0, 0);
    assert(g_ctx.MtpTracker.counters.typing == 1 && g_ctx.MtpTracker.counters.clicks == 1);

    /* D0 exit records what the rules did */
    g_device_key = TRUE;
    g_written_count = 0;
    assert(AppleInputEvtDeviceD0ExitPreInterruptsDisabled(NULL, d3) == STATUS_SUCCESS);
    assert(written(L"PalmOptions") == (300u | 0x01000000u));
    assert(written(L"PalmTypingRejections") == 1 && written(L"PalmEdgeRejections") == 0 &&
           written(L"PalmClicksSuppressed") == 1);
    g_device_key = FALSE;
    memset(g_params, 0, sizeof(g_params));
    device_cleanup();
}

int main(void)
{
    assert(AiAvhdVhfBackoffMs(1) == 100u && AiAvhdVhfBackoffMs(2) == 200u &&
           AiAvhdVhfBackoffMs(7) == 5000u && AiAvhdVhfBackoffMs(30) == 5000u);
    test_publish_keyboard_and_leds();
    test_trackpad_and_power();
    test_bad_reports();
    test_mode_switch_edges();
    test_vhf_backoff_and_version1();
    test_no_interrupt_and_transport_only();
    test_palm_options();
    printf("avhd_sim: all tests passed (kbd submits %d, ptp submits %d, irq acks %lu)\n",
           g_vhf[KBD].submits, g_vhf[TP].submits, (unsigned long)m.irq_acks);
    return 0;
}
