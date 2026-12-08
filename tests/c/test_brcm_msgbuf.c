/* SPDX-License-Identifier: MIT */
/*
 * Host test of m1n1's Broadcom FullMAC port (m1n1_windows/src/brcm_msgbuf.c + brcm_fwil.c)
 * against a simulated dongle. The dongle side is written from the Linux brcmfmac layouts
 * (pcie.c brcmf_pcie_dhi_ringinfo / ring descriptors, msgbuf.c message structs, fweh.h
 * event packets, fwil_types.h join/PMK structs) with its own byte offsets, not from the
 * driver's structs, so a layout or ordering slip in the driver shows up here.
 *
 * Covered: ring setup, hostready-before-posting, max_rxbufpost, ioctl round trips with ring
 * wrap-around, cache maintenance alignment, dongle init (MAC, CLM/TxCap chunking, events,
 * capabilities, interface up), the WPA2-PSK join sequence and structs (PMK, then passphrase
 * retry), the TX flowring, RX completions (802.3 / flags 0 / 802.11), D2H mailbox data, link
 * loss; then brcm_conn.c against a set of simulated access points: escan (v3, v1 fallback,
 * directed probes for hidden networks), choice of the strongest saved network, WPA3-SAE
 * (WSEC_PMK passphrase and the sae_password fallback), WPA2/WPA3 transition with fallback,
 * networks that cannot be joined, wrong SAE password, link quality, reconnect after link
 * loss with backoff, and the late FLOW_RING_DELETE_CMPLT race.
 */
#include <stdarg.h>

#include "brcm_host_test.h"

#include "brcm.h"
#include "brcm_msgbuf.h"
#include "brcm_priv.h"

static int failures;
#define CHECK(c)                                                                                   \
    do {                                                                                           \
        if (!(c)) {                                                                                \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c);                                    \
            failures++;                                                                            \
        }                                                                                          \
    } while (0)

/* ---------- little-endian helpers (dongle side) ---------- */

static void p16(u8 *b, u32 o, u16 v) { b[o] = v; b[o + 1] = v >> 8; }
static void p32(u8 *b, u32 o, u32 v) { p16(b, o, v); p16(b, o + 2, v >> 16); }
static u16 g16(const u8 *b, u32 o) { return b[o] | (b[o + 1] << 8); }
static u32 g32(const u8 *b, u32 o) { return g16(b, o) | ((u32)g16(b, o + 2) << 16); }
static u64 g64(const u8 *b, u32 o) { return g32(b, o) | ((u64)g32(b, o + 4) << 32); }
static void pbe16(u8 *b, u32 o, u16 v) { b[o] = v >> 8; b[o + 1] = v; }
static void pbe32(u8 *b, u32 o, u32 v) { pbe16(b, o, v >> 16); pbe16(b, o + 2, v); }

/* ---------- m1n1 environment ---------- */

struct brcm brcm;
void *adt;

static u64 now_us;
u64 get_ticks(void) { return now_us++; }
u64 ticks_to_msecs(u64 t) { return t / 1000; }
u64 ticks_to_usecs(u64 t) { return t; }

static void dongle_service(void);
void udelay(u32 us)
{
    now_us += us;
    dongle_service();
}
void mdelay(u32 ms) { udelay(ms * 1000); }

static int unaligned_syncs;
void dc_civac_range(void *addr, size_t length)
{
    if (((uintptr_t)addr & 63) || (length & 63) || !length)
        unaligned_syncs++;
}

void *host_memalign(size_t align, size_t size)
{
    return aligned_alloc(align, ALIGN_UP(size, align));
}

u32 read32(u64 addr) { (void)addr; return 0; } /* DART error register: no fault */
void write32(u64 addr, u32 val) { (void)addr; (void)val; }

int adt_path_offset(const void *a, const char *path) { (void)a; (void)path; return -1; }
int adt_path_offset_trace(const void *a, const char *path, int *o) { (void)a; (void)path; (void)o; return -1; }
int adt_get_reg(const void *a, int *p, const char *prop, int i, u64 *addr, u64 *size)
{
    (void)a; (void)p; (void)prop; (void)i; (void)addr; (void)size;
    return -1;
}
struct host_dart { int dummy; };
static struct host_dart the_dart;
static u8 *map_va;
static u64 map_iova, map_len;
dart_dev_t *dart_init_adt(const char *path, int instance, int device, bool keep_pts)
{
    (void)path; (void)instance; (void)device; (void)keep_pts;
    return NULL;
}
dart_dev_t *dart_init(uintptr_t base, u8 device, bool keep_pts, enum dart_type_t type)
{
    CHECK(base == 0x594000000UL && device == 1 && !keep_pts && type == DART_T8110);
    return &the_dart;
}
int dart_map(dart_dev_t *d, uintptr_t iova, void *bfr, size_t len)
{
    CHECK(d == &the_dart && !((uintptr_t)bfr & (SZ_16K - 1)));
    map_va = bfr;
    map_iova = iova;
    map_len = len;
    return 0;
}

/* ---------- TCM ---------- */

#define TCM_SIZE  0x10000
#define SHARED    0x1000
#define RINGINFO  0x2000
#define RINGMEM   0x3000
#define H2D_W     0x4000
#define H2D_R     0x4100
#define D2H_W     0x4200
#define D2H_R     0x4300
static u8 tcm[TCM_SIZE];

u32 tcm_read32(u32 off) { CHECK(off + 4 <= TCM_SIZE); return g32(tcm, off); }
void tcm_write32(u32 off, u32 v) { CHECK(off + 4 <= TCM_SIZE); p32(tcm, off, v); }
u16 tcm_read16(u32 off) { CHECK(off + 2 <= TCM_SIZE); return g16(tcm, off); }
static bool del_pending[4]; /* flowring id whose delete has not been answered yet */
static int busy_ring_idx_writes; /* host writes to the indices of such a ring */
void tcm_write16(u32 off, u16 v)
{
    CHECK(off + 2 <= TCM_SIZE);
    for (u32 id = 2; id < 4; id++)
        if (del_pending[id] && (off == H2D_W + 4 * id || off == H2D_R + 4 * id))
            busy_ring_idx_writes++;
    p16(tcm, off, v);
}
void brcm_console_poll(void) {}

static int doorbells, hostready, doorbells_before_hostready;
void pcie_write32(u32 reg, u32 val)
{
    if (reg == 0x140 || reg == 0xa20) { /* H2D_MAILBOX_0 */
        CHECK(val == 1);
        CHECK(reg == 0x140); /* no SHARED_DAR in this firmware */
        doorbells++;
        if (!hostready)
            doorbells_before_hostready++;
        dongle_service();
    } else if (reg == 0x144 || reg == 0xa24) { /* H2D_MAILBOX_1: hostready */
        hostready++;
    }
}

/* ---------- the dongle ---------- */

static u8 *host(u64 iova, u32 len)
{
    CHECK(map_va && iova >= map_iova && iova + len <= map_iova + map_len);
    if (!(map_va && iova >= map_iova && iova + len <= map_iova + map_len)) {
        static u8 junk[8192];
        return junk;
    }
    return map_va + (iova - map_iova);
}

struct dring {
    u64 iova;
    u16 depth, item, idx; /* idx: device read (H2D) or write (D2H) position */
};
static struct dring h2d[4]; /* control submit, rx post, TX flowrings (ids 2 and 3) */
static struct dring d2h[3]; /* control complete, TX complete, RX complete */

struct dbuf {
    u32 id;
    u64 addr;
    u16 len;
};
#define NBUF 512
static struct dbuf rx_free[NBUF], ev_free[NBUF], io_free[NBUF];
static int n_rx, n_ev, n_io;

static u8 fw_mac[6];
static const u8 ap_mac[6] = {0xa0, 0xb1, 0xc2, 0xd3, 0xe4, 0xf5};

/* firmware call log */
struct call {
    u32 cmd;
    char name[32];
    u8 data[1600];
    u32 len;
};
#define NCALL 1024
static struct call calls[NCALL];
static int ncalls;

/* fake firmware state */
static u8 clm_got[8192];
static u32 clm_len_got, clm_chunks, txcap_chunks;
static u16 clm_flags[8], txcap_flag;
static u8 event_mask[32];
static u32 event_mask_len;
static bool fw_is_up, sup_wpa, allmulti;
static u32 pm_mode = 99, infra = 99, wpa_auth, wsec, auth = 99, mfp = 99;
static u8 pmk_key[256];
static u16 pmk_len, pmk_flags;
static u8 good_pmk[32];
static const char good_pass[] = "correct horse battery";
static int joins, h2d_mb_ds_ack, flow_creates, flow_deletes;
static u8 last_join[128];
static u32 last_join_len;

/* capabilities, scan interface, SAE password, refusals */
static char fake_cap[400] =
    "ap sta wme 802.11d 802.11h rm cqa cac dualband ampdu ampdu_tx ampdu_rx amsdurx tdls "
    "radio_pwrsave p2p proptxstatus mchan wds dwds p2po anqpo vht-prop-rates dfrts "
    "txpwrcache stbc-tx stbc-rx-1ss epno pfnx wnm bsstrans mfp ndoe rssi_mon cptlv-4 sae "
    "idsup idauth\n";
static u16 fake_scan_ver = 3;
static u32 escan_max_ver = 4; /* escan layouts above this are refused (BCME_VERSION) */
static char refuse_iovar[32];
static bool refuse_wsec_passphrase;
static u32 mpc = 1, wpaie_len;
static u8 sae_pw[256];
static u16 sae_pw_len;
static int key_src; /* 1: the last key came through WSEC_PMK, 2: through sae_password */
static int escans;
static bool escan_inject_bad; /* one malformed result (buflen under the header) per scan */
#define CH6_SIM 0x1006
static u32 escan_ver_got, escan_nssid;
static char escan_ssids[10][33];

/* the simulated access points */
enum { AP_PSK, AP_SAE, AP_TRANS, AP_OPEN, AP_WEP, AP_TKIP, AP_ENT, AP_PSK_MFPR,
       AP_FT_PSK /* 802.11r only: FT-PSK, no PSK */, AP_PSK_FT /* PSK and FT-PSK */ };
struct fake_ap {
    const char *ssid;
    u8 bssid[6];
    u16 chanspec;
    s16 rssi;
    int sec;
    const char *pass; /* test-only fake passwords */
    const u8 *pmk;
    int hidden;     /* 1: empty SSID in beacons, 2: zeroed SSID; both answer directed probes */
    bool noscan;    /* the scan never sees it, the join scan does (e.g. a DFS channel) */
    bool off;       /* out of range */
    bool sae_fails; /* the AP's WPA3 side is broken (transition fallback) */
};
#define MAX_AP 10
static struct fake_ap aps[MAX_AP];
static int naps;
static const struct fake_ap *cur_ap;

/* every join request the firmware got, with the security state it was made in */
struct join_rec {
    char ssid[33];
    u32 wpa_auth, auth, wsec, mfp, wpaie_len;
    u16 pmk_flags;
    int key_src;
    u8 bssid[6];
    u32 nchan;
    u16 chanspec;
    int result; /* 0 joined, 1 not found, 2 SAE auth failed, 3 4-way handshake failed */
};
static struct join_rec jlog[64];
static int njlog;

/* flowring races: TX statuses and delete completions the firmware has not sent yet */
static bool hold_txstatus, hold_delete;
/* late_flush: a deleted ring's frames get their TX status after the delete completion (the
   firmware flushes them; Linux msgbuf.c brcmf_msgbuf_process_txstatus) instead of never */
static bool late_flush;
struct held_tx {
    u32 id;
    u16 ring;
    bool flushed; /* its ring was deleted: the chip no longer reads the buffer, only its TX
                     status is still to come */
    u64 addr;     /* the frame's data buffer, the chip's until its TX status (or the flush) */
};
static struct held_tx held[512];
static int n_held, held_deletes;
static u16 held_del_ids[16];
static u16 ring_gen;
static u64 flow_addr[16];
static u16 flow_ids[16];
static int reused_in_flight; /* TX posts whose data buffer the chip still holds */

struct pend_event {
    u32 type, status, reason;
    u16 flags, dlen;
    u8 data[400];
};
static struct pend_event evq[96];
static int evq_n;
static void queue_event_data(u32 type, u32 status, u32 reason, u16 flags, const u8 *d, u16 dlen)
{
    CHECK(evq_n < 96 && dlen <= sizeof(evq[0].data));
    if (evq_n >= 96 || dlen > sizeof(evq[0].data))
        return;
    struct pend_event *e = &evq[evq_n++];
    memset(e, 0, sizeof(*e));
    e->type = type;
    e->status = status;
    e->reason = reason;
    e->flags = flags;
    e->dlen = dlen;
    if (dlen)
        memcpy(e->data, d, dlen);
}
static void queue_event(u32 type, u32 status, u32 reason, u16 flags)
{
    queue_event_data(type, status, reason, flags, NULL, 0);
}

static void d2h_put(int ring, const u8 *msg, u32 len)
{
    struct dring *r = &d2h[ring];
    CHECK(r->depth && len <= r->item);
    u16 host_r = tcm_read16(D2H_R + 4 * ring);
    CHECK((u16)((r->idx + 1) % r->depth) != host_r); /* ring full */
    u8 *item = host(r->iova + (u64)r->idx * r->item, r->item);
    memset(item, 0, r->item);
    memcpy(item, msg, len);
    r->idx = (r->idx + 1) % r->depth;
    tcm_write16(D2H_W + 4 * ring, r->idx);
}

static s16 fw_escan(const u8 *data, u32 dlen);
static void fw_join(const u8 *data, u32 dlen);
static s16 fw_ioctl(u32 cmd, const u8 *in, u32 in_len, u32 out_len, u8 *resp, u32 *resp_len)
{
    struct call *c = &calls[ncalls < NCALL ? ncalls++ : NCALL - 1];
    memset(c, 0, sizeof(*c));
    c->cmd = cmd;
    const u8 *data = in;
    u32 dlen = in_len;
    if (cmd == 262 || cmd == 263) {
        u32 nl = 0;
        while (nl < in_len && in[nl])
            nl++;
        CHECK(nl < in_len && nl < sizeof(c->name));
        memcpy(c->name, in, nl);
        data = in + nl + 1;
        dlen = in_len - nl - 1;
    }
    c->len = min(dlen, (u32)sizeof(c->data));
    memcpy(c->data, data, c->len);
    *resp_len = 0;

    if (cmd == 262) { /* GET_VAR: the answer replaces the request */
        memset(resp, 0, out_len);
        *resp_len = out_len;
        if (!strcmp(c->name, "cur_etheraddr"))
            memcpy(resp, fw_mac, 6);
        else if (!strcmp(c->name, "ver"))
            strcpy((char *)resp, "wl0: Oct 10 2025 01:02:03 version 23.10.1040.4 FWID 01-0\nx");
        else if (!strcmp(c->name, "clmver"))
            strcpy((char *)resp, "API: 20.0 Data: Apple.J613");
        else if (!strcmp(c->name, "event_msgs_ext")) {
            CHECK(dlen == 36 && data[0] == 1 && data[1] == 0 && data[2] == 32 && data[3] == 32);
            resp[0] = 1;
            resp[2] = 27;
            resp[3] = 27;
            memset(resp + 4, 0xff, 27); /* the firmware's own default mask */
        } else if (!strcmp(c->name, "join_ver")) {
            p16(resp, 0, 1);
            p16(resp, 2, 8);
            p16(resp, 4, 1);
        } else if (!strcmp(c->name, "mfp"))
            p32(resp, 0, 0);
        else if (!strcmp(c->name, "sup_wpa"))
            p32(resp, 0, 1);
        else if (!strcmp(c->name, "mpc"))
            p32(resp, 0, 1);
        else if (!strcmp(c->name, "country")) {
            memcpy(resp, "XZ\0\0", 4);
            p32(resp, 4, 11);
            memcpy(resp + 8, "XZ\0\0", 4);
        } else if (!strcmp(c->name, "cap")) {
            CHECK(out_len >= 4 + strlen(fake_cap) + 1);
            strcpy((char *)resp, fake_cap);
        } else if (!strcmp(c->name, "scan_ver") && fake_scan_ver) {
            p16(resp, 0, 1);
            p16(resp, 2, 6);
            p16(resp, 4, fake_scan_ver);
        } else if (!strcmp(c->name, "chanspec") && cur_ap) {
            p32(resp, 0, cur_ap->chanspec);
        } else {
            *resp_len = 0;
            return -23; /* BCME_UNSUPPORTED */
        }
        return 0;
    }
    if (cmd == 263) { /* SET_VAR */
        if (refuse_iovar[0] && !strcmp(c->name, refuse_iovar))
            return -23;
        if (!strcmp(c->name, "cur_etheraddr")) {
            CHECK(dlen == 6);
            memcpy(fw_mac, data, 6);
        } else if (!strcmp(c->name, "clmload") || !strcmp(c->name, "txcapload")) {
            /* struct brcmf_dload_data_le: flag, dload_type, len, crc, data */
            u16 flag = g16(data, 0);
            CHECK(g16(data, 2) == 2); /* DL_TYPE_CLM for every blob */
            u32 n = g32(data, 4);
            CHECK(g32(data, 8) == 0 && n + 12 == dlen && n <= 1400);
            if (c->name[0] == 'c') {
                if (clm_chunks < 8)
                    clm_flags[clm_chunks] = flag;
                clm_chunks++;
                memcpy(clm_got + clm_len_got, data + 12, n);
                clm_len_got += n;
            } else {
                txcap_flag = flag;
                txcap_chunks++;
            }
        } else if (!strcmp(c->name, "event_msgs_ext")) {
            CHECK(data[0] == 1 && data[1] == 3 && dlen == 4u + data[2]);
            event_mask_len = data[2];
            memcpy(event_mask, data + 4, min(event_mask_len, 32u));
        } else if (!strcmp(c->name, "wpa_auth"))
            wpa_auth = g32(data, 0);
        else if (!strcmp(c->name, "wsec"))
            wsec = g32(data, 0);
        else if (!strcmp(c->name, "auth"))
            auth = g32(data, 0);
        else if (!strcmp(c->name, "mfp"))
            mfp = g32(data, 0);
        else if (!strcmp(c->name, "sup_wpa"))
            sup_wpa = g32(data, 0);
        else if (!strcmp(c->name, "allmulti"))
            allmulti = g32(data, 0);
        else if (!strcmp(c->name, "mpc"))
            mpc = g32(data, 0);
        else if (!strcmp(c->name, "wpaie"))
            wpaie_len = dlen;
        else if (!strcmp(c->name, "sae_password")) {
            CHECK(dlen == 258);
            sae_pw_len = g16(data, 0);
            memcpy(sae_pw, data + 2, 256);
            key_src = 2;
            /* a firmware may hand a SET's buffer back in the response (unverified for the
               BCM4388; brcmfmac copies whatever comes back): the driver must not keep it */
            memcpy(resp, in, min(in_len, out_len));
            *resp_len = min(in_len, out_len);
        } else if (!strcmp(c->name, "escan"))
            return fw_escan(data, dlen);
        else if (!strcmp(c->name, "join")) {
            CHECK(fw_is_up && infra == 1 && sup_wpa);
            joins++;
            last_join_len = min(dlen, (u32)sizeof(last_join));
            memcpy(last_join, data, last_join_len);
            fw_join(data, dlen);
        }
        return 0;
    }
    switch (cmd) {
        case 2: fw_is_up = true; return 0;          /* UP */
        case 86: pm_mode = g32(in, 0); return 0;    /* SET_PM */
        case 20: infra = g32(in, 0); return 0;      /* SET_INFRA */
        case 268:                                   /* SET_WSEC_PMK */
            CHECK(in_len == 262); /* brcmf_wsec_pmk_le: key_len, flags, key[256], opt_len */
            if (refuse_wsec_passphrase && g16(in, 2) == 1)
                return -23;
            key_src = 1;
            pmk_len = g16(in, 0);
            pmk_flags = g16(in, 2);
            memcpy(pmk_key, in + 4, 256);
            memcpy(resp, in, min(in_len, out_len)); /* echoed, as for sae_password */
            *resp_len = min(in_len, out_len);
            return 0;
        case 98: /* GET_REVINFO */
            memset(resp, 0, out_len);
            CHECK(out_len >= 68);
            p32(resp, 11 * 4, 0x4388);
            p32(resp, 3 * 4, 4);
            *resp_len = out_len;
            return 0;
        case 23: /* GET_BSSID */
            memcpy(resp, cur_ap ? cur_ap->bssid : ap_mac, 6);
            *resp_len = 6;
            return 0;
        case 12: /* GET_RATE, 500 kbit/s units */
            p32(resp, 0, 866);
            *resp_len = 4;
            return 0;
        case 127: /* GET_RSSI */
            p32(resp, 0, (u32)(cur_ap ? cur_ap->rssi : -47));
            *resp_len = out_len;
            return 0;
        case 52: /* DISASSOC */
            queue_event(BRCM_E_LINK, 0, 0, 0);
            cur_ap = NULL;
            return 0;
        case 185: case 187: case 258: case 219: /* scan times, fakefrag */
            return 0;
        default:
            return -23;
    }
}

/* ---------- simulated access points: escan results and joins ---------- */

/* RSN element (802.11-2020 9.4.2.24) for the AP's security; 0 bytes for open/WEP */
static u32 rsn_ie(u8 *b, int sec)
{
    u8 akm[2];
    u32 nakm = 0;
    u16 rcaps = 0;
    switch (sec) {
        case AP_PSK: case AP_TKIP: akm[nakm++] = 2; break;
        case AP_PSK_MFPR: akm[nakm++] = 2; rcaps = 0xc0; break;
        case AP_SAE: akm[nakm++] = 8; rcaps = 0xc0; break;        /* MFPC + MFPR */
        case AP_TRANS: akm[nakm++] = 2; akm[nakm++] = 8; rcaps = 0x80; break; /* MFPC */
        case AP_ENT: akm[nakm++] = 1; break;
        case AP_FT_PSK: akm[nakm++] = 4; break;
        case AP_PSK_FT: akm[nakm++] = 2; akm[nakm++] = 4; break;
        default: return 0;
    }
    u8 cipher = sec == AP_TKIP ? 2 : 4;
    u32 o = 2;
    p16(b, o, 1);
    o += 2;
    memcpy(b + o, "\x00\x0f\xac", 3);
    b[o + 3] = cipher; /* group */
    o += 4;
    p16(b, o, 1);
    o += 2;
    memcpy(b + o, "\x00\x0f\xac", 3);
    b[o + 3] = cipher; /* pairwise */
    o += 4;
    p16(b, o, nakm);
    o += 2;
    for (u32 i = 0; i < nakm; i++, o += 4) {
        memcpy(b + o, "\x00\x0f\xac", 3);
        b[o + 3] = akm[i];
    }
    p16(b, o, rcaps);
    o += 2;
    b[0] = 48;
    b[1] = o - 2;
    return o;
}

/* one brcmf_escan_result_le (buflen, version, sync_id, bss_count) + brcmf_bss_info_le */
static void queue_scan_result(const struct fake_ap *ap, u16 sync, bool show_ssid, s16 rssi)
{
    static u8 d[400];
    memset(d, 0, sizeof(d));
    u8 *bi = d + 12;
    u32 ie = 128; /* IEs right after the fixed bss_info */
    u32 sl = strlen(ap->ssid);
    bool zeroed = !show_ssid && ap->hidden == 2;
    u32 bl = show_ssid || zeroed ? sl : 0;
    bi[ie] = 0; /* SSID element, like a beacon */
    bi[ie + 1] = bl;
    if (show_ssid)
        memcpy(bi + ie + 2, ap->ssid, sl);
    u32 o = ie + 2 + bl;
    o += rsn_ie(bi + o, ap->sec);
    p32(bi, 0, 109);
    p32(bi, 4, o);
    memcpy(bi + 8, ap->bssid, 6);
    p16(bi, 14, 100);
    p16(bi, 16, 0x0001 | (ap->sec != AP_OPEN ? 0x0010 : 0)); /* ESS, privacy */
    bi[18] = bl;
    if (show_ssid)
        memcpy(bi + 19, ap->ssid, sl);
    p16(bi, 72, ap->chanspec);
    p16(bi, 78, (u16)rssi);
    p16(bi, 116, ie);
    p32(bi, 120, o - ie);
    p32(d, 0, 12 + o);
    p32(d, 4, 109);
    p16(d, 8, sync);
    p16(d, 10, 1);
    queue_event_data(BRCM_E_ESCAN_RESULT, 8 /* PARTIAL */, 0, 0, d, 12 + o);
}

/* "escan" (brcmf_escan_params_le + scan params v1/v2/v3/v4 + SSID list) */
static s16 fw_escan(const u8 *data, u32 dlen)
{
    escans++;
    CHECK(dlen >= 8 + 64);
    if (dlen < 8 + 64)
        return -2;
    u32 ver = g32(data, 0);
    escan_ver_got = ver;
    if (ver > escan_max_ver)
        return -37; /* BCME_VERSION */
    CHECK(g16(data, 4) == 1 && mpc == 0); /* start; brcmf_scan_config_mpc */
    u16 sync = g16(data, 6);
    const u8 *p = data + 8;
    u32 fixed, t;
    if (ver < 2) {
        fixed = 64;
        t = 44;
        CHECK(!memcmp(p + 36, "\xff\xff\xff\xff\xff\xff", 6) && p[42] == 2 && p[43] == 0);
    } else {
        fixed = ver >= 4 ? 76 : 72;
        t = ver >= 4 ? 56 : 52;
        CHECK(g16(p, 0) == ver && g16(p, 2) == fixed);
        CHECK(!memcmp(p + 40, "\xff\xff\xff\xff\xff\xff", 6) && p[46] == 2 && g32(p, 48) == 0);
    }
    CHECK(g32(p, t) == 0xffffffff && g32(p, t + 4) == 0xffffffff &&
          g32(p, t + 8) == 0xffffffff && g32(p, t + 12) == 0xffffffff);
    CHECK(g32(p, 0 + (ver < 2 ? 0 : 4)) == 0); /* the params' own SSID: none (wildcard) */
    u32 cn = g32(p, t + 16), nch = cn & 0xffff, nss = cn >> 16;
    CHECK(nch == 0 && nss >= 1 && nss <= 10 && dlen == 8 + fixed + nss * 36);
    if (nch || nss < 1 || nss > 10 || dlen != 8 + fixed + nss * 36)
        return -2;
    escan_nssid = nss;
    memset(escan_ssids, 0, sizeof(escan_ssids));
    for (u32 i = 0; i < nss; i++) {
        const u8 *s = p + fixed + 36 * i;
        u32 l = g32(s, 0);
        CHECK(l <= 32);
        memcpy(escan_ssids[i], s + 4, min(l, 32u));
    }
    CHECK(escan_ssids[0][0] == 0); /* the wildcard SSID first, like cfg80211 */
    for (int a = 0; a < naps; a++) {
        const struct fake_ap *ap = &aps[a];
        if (ap->off || ap->noscan)
            continue;
        bool directed = false;
        for (u32 i = 1; i < nss; i++)
            directed |= !strcmp(escan_ssids[i], ap->ssid);
        if (!ap->hidden) { /* reported twice (beacon, probe response): kept once */
            queue_scan_result(ap, sync, true, ap->rssi - 6);
            queue_scan_result(ap, sync, true, ap->rssi);
        } else {
            queue_scan_result(ap, sync, false, ap->rssi);
            if (directed)
                queue_scan_result(ap, sync, true, ap->rssi);
        }
    }
    if (escan_inject_bad) {
        /* a malformed result: buflen 0 (under the 12-byte escan header), a bss_info that
           claims 16 MiB with an IE block of almost that size */
        static u8 bad[12 + 128 + 8];
        memset(bad, 0, sizeof(bad));
        p32(bad, 0, 0);
        p32(bad, 4, 109);
        p16(bad, 8, sync);
        p16(bad, 10, 1);
        u8 *bi = bad + 12;
        p32(bi, 0, 109);
        p32(bi, 4, 0x1000000);
        memcpy(bi + 8, "\x02\x00\x00\x00\x00\xee", 6);
        p16(bi, 16, 0x0011);
        bi[18] = 3;
        memcpy(bi + 19, "Bad", 3);
        p16(bi, 72, CH6_SIM);
        p16(bi, 78, (u16)-30);
        p16(bi, 116, 128);
        p32(bi, 120, 0x00ffff00);
        queue_event_data(BRCM_E_ESCAN_RESULT, 8 /* PARTIAL */, 0, 0, bad, sizeof(bad));
    }
    u8 f[12] = {0};
    p32(f, 0, 12);
    p32(f, 4, 109);
    p16(f, 8, sync);
    queue_event_data(BRCM_E_ESCAN_RESULT, 0 /* SUCCESS: scan complete */, 0, 0, f, 12);
    return 0;
}

/* "join" (brcmf_ext_join_params_le v1): the firmware's join scan, SAE or the 4-way handshake */
static void fw_join(const u8 *data, u32 dlen)
{
    CHECK(dlen >= 76 && g16(data, 0) == 1 && g16(data, 60) == 1);
    u32 sl = g32(data, 4);
    CHECK(sl >= 1 && sl <= 32);
    if (dlen < 76 || sl < 1 || sl > 32)
        return;
    u32 nch = g32(data, 72);
    CHECK(nch <= 1 && dlen == (nch ? 80u : 76u) && g16(data, 70) == 0); /* list padded to 4 */
    u16 cs = nch ? g16(data, 76) : 0;
    if (nch) /* a targeted join: one channel, cfg80211's join dwell times */
        CHECK(g32(data, 44) == 16 && g32(data, 48) == 320 && g32(data, 52) == 400);
    else
        CHECK(g32(data, 44) == 0xffffffff && g32(data, 48) == 0xffffffff &&
              g32(data, 52) == 0xffffffff);
    const u8 *bssid = data + 64;
    bool any = !memcmp(bssid, "\xff\xff\xff\xff\xff\xff", 6);
    struct join_rec *j = &jlog[njlog < 64 ? njlog++ : 63];
    memset(j, 0, sizeof(*j));
    memcpy(j->ssid, data + 8, sl);
    j->wpa_auth = wpa_auth;
    j->auth = auth;
    j->wsec = wsec;
    j->mfp = mfp;
    j->wpaie_len = wpaie_len;
    j->pmk_flags = pmk_flags;
    j->key_src = key_src;
    memcpy(j->bssid, bssid, 6);
    j->nchan = nch;
    j->chanspec = cs;

    bool sae = wpa_auth == 0x40000;
    const struct fake_ap *ap = NULL;
    for (int a = 0; a < naps; a++) {
        const struct fake_ap *x = &aps[a];
        if (x->off || strlen(x->ssid) != sl || memcmp(x->ssid, data + 8, sl))
            continue;
        if ((!any && memcmp(x->bssid, bssid, 6)) || (nch && x->chanspec != cs))
            continue;
        /* the join scan only takes a BSS whose security matches the request */
        bool ap_sae = x->sec == AP_SAE || x->sec == AP_TRANS;
        bool ap_psk = x->sec == AP_PSK || x->sec == AP_TRANS || x->sec == AP_TKIP ||
                      x->sec == AP_PSK_FT; /* an FT-only AP refuses the plain PSK AKM */
        if (sae ? !ap_sae : !ap_psk)
            continue;
        if (!ap || x->rssi > ap->rssi)
            ap = x;
    }
    if (!ap) {
        j->result = 1;
        queue_event(BRCM_E_SET_SSID, 3 /* NO_NETWORKS */, 0, 0);
        return;
    }
    if (sae) {
        /* cfg80211.c with the SAE offload: auth SAE, PMF on, no RSN element from the host */
        CHECK(auth == 3 && wpaie_len == 0 && mfp >= 1 && (wsec & 4));
        const u8 *pw = key_src == 2 ? sae_pw : pmk_key;
        u32 pwl = key_src == 2 ? sae_pw_len : (pmk_flags == 1 ? pmk_len : 0);
        bool ok = !ap->sae_fails && ap->pass && pwl == strlen(ap->pass) &&
                  !memcmp(pw, ap->pass, pwl);
        j->result = ok ? 0 : 2;
        queue_event(BRCM_E_AUTH, ok ? 0 : 1, ok ? 0 : 15, 0);
        if (!ok) {
            queue_event(BRCM_E_SET_SSID, 1 /* FAIL */, 0, 0);
            return;
        }
        cur_ap = ap;
        queue_event(BRCM_E_SET_SSID, 0, 0, 0);
        queue_event(BRCM_E_LINK, 0, 0, 1);
        queue_event(BRCM_E_PSK_SUP, 6, 0, 0);
        return;
    }
    CHECK(wpa_auth == 0x80 && !auth && (wsec & 4) && wpaie_len == 22 && (mfp == 0 || mfp == 99));
    bool key_ok =
        (pmk_flags == 0 && pmk_len == 32 && ap->pmk && !memcmp(pmk_key, ap->pmk, 32)) ||
        (pmk_flags == 1 && ap->pass && pmk_len == strlen(ap->pass) &&
         !memcmp(pmk_key, ap->pass, pmk_len));
    j->result = key_ok ? 0 : 3;
    if (key_ok)
        cur_ap = ap;
    queue_event(BRCM_E_SET_SSID, 0, 0, 0);
    queue_event(BRCM_E_LINK, 0, 0, 1);
    queue_event(BRCM_E_PSK_SUP, key_ok ? 6 : 7, 0, 0);
}

/* ---------- TX status / flowring delete completion (held for the race tests) ---------- */

static void tx_status(u32 id, u16 ring)
{
    u8 st[24] = {0};
    st[0] = 0x10;
    p32(st, 4, id);
    p16(st, 10, ring);
    d2h_put(1, st, 16);
}

static void flowring_delete_cmplt(u16 id)
{
    u8 c[24] = {0};
    c[0] = 0x06;
    p16(c, 10, id);
    d2h_put(0, c, 24);
    del_pending[id & 3] = false;
}

static void release_held_deletes(void)
{
    for (int i = 0; i < held_deletes; i++)
        flowring_delete_cmplt(held_del_ids[i]);
    held_deletes = 0;
}

static void release_held_tx(void)
{
    for (int i = 0; i < n_held; i++)
        tx_status(held[i].id, held[i].ring);
    n_held = 0;
}

/* the late TX statuses of a deleted (flushed) ring's frames */
static int release_flushed_tx(void)
{
    int k = 0, n = 0;
    for (int i = 0; i < n_held; i++) {
        if (held[i].flushed) {
            tx_status(held[i].id, held[i].ring);
            n++;
        } else {
            held[k++] = held[i];
        }
    }
    n_held = k;
    return n;
}

static void dongle_msg(int ring, const u8 *m)
{
    u8 type = m[0];
    if (ring >= 2) { /* TX flowring (id 2 or 3): msgbuf_tx_msghdr */
        CHECK(type == 0x0f && m[23] == 1 && (m[22] & 7) == 1);
        u32 dlen = g16(m, 42);
        u64 addr = g64(m, 32);
        for (int i = 0; i < n_held; i++)
            if (!held[i].flushed && held[i].addr == addr)
                reused_in_flight++;
        static u8 frame[2048];
        memcpy(frame, m + 8, 14);
        memcpy(frame + 14, host(addr, dlen), dlen);
        extern void dongle_tx(const u8 *f, u32 len);
        dongle_tx(frame, 14 + dlen);
        if (hold_txstatus) {
            if (n_held < 512)
                held[n_held++] = (struct held_tx){g32(m, 4), (u16)ring, false, addr};
            return;
        }
        tx_status(g32(m, 4), ring);
        return;
    }
    switch (type) {
        case 0x11: /* RXBUF_POST */
            CHECK(ring == 1 && g16(m, 10) >= 1536);
            if (n_rx < NBUF)
                rx_free[n_rx++] = (struct dbuf){g32(m, 4), g64(m, 24), g16(m, 10)};
            break;
        case 0x0d: /* EVENT_BUF_POST */
        case 0x0b: /* IOCTLRESP_BUF_POST */
            CHECK(ring == 0 && g16(m, 8) >= 2048);
            if (type == 0x0d && n_ev < NBUF)
                ev_free[n_ev++] = (struct dbuf){g32(m, 4), g64(m, 16), g16(m, 8)};
            if (type == 0x0b && n_io < NBUF)
                io_free[n_io++] = (struct dbuf){g32(m, 4), g64(m, 16), g16(m, 8)};
            break;
        case 0x09: { /* IOCTLPTR_REQ */
            CHECK(ring == 0 && g32(m, 4) == 0xfffe);
            u32 cmd = g32(m, 8);
            u16 trans = g16(m, 12), in_len = g16(m, 14), out_len = g16(m, 16);
            CHECK(in_len <= 1518 && out_len <= 8192);
            static u8 in[2048], resp[8192];
            memcpy(in, host(g64(m, 24), in_len), in_len);
            u32 resp_len = 0;
            s16 status = fw_ioctl(cmd, in, in_len, out_len, resp, &resp_len);
            u8 ack[24] = {0};
            ack[0] = 0x0a;
            p32(ack, 4, 0xfffe);
            d2h_put(0, ack, 24);
            CHECK(n_io > 0);
            if (n_io <= 0)
                break;
            struct dbuf b = io_free[0];
            memmove(io_free, io_free + 1, --n_io * sizeof(*io_free));
            memcpy(host(b.addr, min(resp_len, (u32)b.len)), resp, min(resp_len, (u32)b.len));
            u8 c[24] = {0};
            c[0] = 0x0c;
            p32(c, 4, b.id);
            p16(c, 8, (u16)status);
            p16(c, 12, resp_len);
            p16(c, 14, trans);
            p32(c, 16, cmd);
            d2h_put(0, c, 24);
            break;
        }
        case 0x03: { /* FLOW_RING_CREATE */
            u16 id = g16(m, 22);
            CHECK(ring == 0 && (id == 2 || id == 3) && m[20] == 0);
            id &= 3;
            u8 c[24] = {0};
            c[0] = 0x04;
            p16(c, 10, id);
            if (del_pending[id]) {
                /* that ring id is still the firmware's (its delete is not answered):
                   refused, like any id in use (status unverified on the BCM4388) */
                p16(c, 8, 4);
                d2h_put(0, c, 24);
                break;
            }
            CHECK(tcm_read16(H2D_W + 4 * id) == 0 && tcm_read16(H2D_R + 4 * id) == 0);
            h2d[id] = (struct dring){g64(m, 32), g16(m, 28), g16(m, 30), 0};
            CHECK(h2d[id].depth >= 64 && h2d[id].item == 48);
            if (flow_creates < 16) {
                flow_addr[flow_creates] = h2d[id].iova;
                flow_ids[flow_creates] = id;
            }
            flow_creates++;
            ring_gen++;
            d2h_put(0, c, 24);
            break;
        }
        case 0x05: { /* FLOW_RING_DELETE */
            u16 id = g16(m, 8);
            CHECK(ring == 0 && (id == 2 || id == 3) && h2d[id & 3].depth);
            id &= 3;
            memset(&h2d[id], 0, sizeof(h2d[id]));
            flow_deletes++;
            del_pending[id] = true;
            /* frames still in the deleted ring: no TX status at all, or (late_flush) one
               after the delete completion */
            int k = 0;
            for (int i = 0; i < n_held; i++) {
                if (held[i].ring == id && !held[i].flushed) {
                    if (!late_flush)
                        continue;
                    held[i].flushed = true;
                }
                held[k++] = held[i];
            }
            n_held = k;
            if (hold_delete) {
                if (held_deletes < 16)
                    held_del_ids[held_deletes++] = id;
                break;
            }
            flowring_delete_cmplt(id);
            break;
        }
        case 0x23: /* H2D_MAILBOX_DATA */
            CHECK(ring == 0 && m[1] == 0xff);
            if (g32(m, 8) == 2)
                h2d_mb_ds_ack++;
            break;
        default:
            printf("dongle: unexpected message 0x%x on ring %d\n", type, ring);
            failures++;
    }
}

static void deliver_event(const struct pend_event *e)
{
    CHECK(n_ev > 0);
    if (n_ev <= 0)
        return;
    struct dbuf b = ev_free[0];
    memmove(ev_free, ev_free + 1, --n_ev * sizeof(*ev_free));
    static u8 pkt[72 + 1024];
    u32 plen = 72 + (e->dlen ? e->dlen : 8);
    memset(pkt, 0, sizeof(pkt));
    memcpy(pkt, fw_mac, 6);
    memcpy(pkt + 6, ap_mac, 6);
    pbe16(pkt, 12, 0x886c);
    pbe16(pkt, 14, 0x8001); /* brcm_ethhdr subtype */
    pbe16(pkt, 16, 48 + 8);
    pkt[19] = 0x00, pkt[20] = 0x10, pkt[21] = 0x18; /* BRCM OUI */
    pbe16(pkt, 22, 1);
    u8 *em = pkt + 24; /* brcmf_event_msg_be */
    pbe16(em, 0, 2);
    pbe16(em, 2, e->flags);
    pbe32(em, 4, e->type);
    pbe32(em, 8, e->status);
    pbe32(em, 12, e->reason);
    pbe32(em, 20, plen - 72);
    memcpy(em + 24, ap_mac, 6);
    memcpy(em + 30, "wlan0", 5);
    memcpy(pkt + 72, e->data, e->dlen);
    memcpy(host(b.addr, plen), pkt, plen);
    u8 c[24] = {0};
    c[0] = 0x0e;
    p32(c, 4, b.id);
    p16(c, 12, plen);
    d2h_put(0, c, 24);
}

static void load_rings(void)
{
    if (h2d[0].depth)
        return;
    for (int i = 0; i < 5; i++) {
        u32 d = RINGMEM + 16 * i;
        struct dring r = {g64(tcm, d + 8), g16(tcm, d + 4), g16(tcm, d + 6), 0};
        if (i < 2)
            h2d[i] = r;
        else
            d2h[i - 2] = r;
    }
}

static int in_service;
static void dongle_service(void)
{
    if (in_service || !map_va)
        return;
    in_service = 1;
    load_rings();
    for (int ring = 0; ring < 4; ring++) {
        struct dring *r = &h2d[ring];
        if (!r->depth)
            continue;
        u16 w = tcm_read16(H2D_W + 4 * ring);
        CHECK(w < r->depth);
        while (r->idx != w && w < r->depth) {
            dongle_msg(ring, host(r->iova + (u64)r->idx * r->item, r->item));
            r->idx = (r->idx + 1) % r->depth;
        }
        tcm_write16(H2D_R + 4 * ring, r->idx);
    }
    while (evq_n && n_ev) {
        deliver_event(&evq[0]);
        memmove(evq, evq + 1, --evq_n * sizeof(*evq));
    }
    in_service = 0;
}

/* ---------- traffic ---------- */

static u8 tx_seen[2048];
static u32 tx_seen_len, tx_count;
void dongle_tx(const u8 *f, u32 len)
{
    memcpy(tx_seen, f, len);
    tx_seen_len = len;
    tx_count++;
}

static void inject_rx(const u8 *frame, u32 len, u16 offset, u16 flags)
{
    CHECK(n_rx > 0);
    if (n_rx <= 0)
        return;
    struct dbuf b = rx_free[0];
    memmove(rx_free, rx_free + 1, --n_rx * sizeof(*rx_free));
    memcpy(host(b.addr + offset, len), frame, len);
    u8 c[40] = {0};
    c[0] = 0x12;
    p32(c, 4, b.id);
    p16(c, 14, len);
    p16(c, 16, offset);
    p16(c, 18, flags);
    d2h_put(2, c, 40);
}

static void d2h_mailbox(u32 data)
{
    u8 c[24] = {0};
    c[0] = 0x24;
    p32(c, 12, data);
    d2h_put(0, c, 24);
}

static u8 rx_last[2048];
static u32 rx_last_len, rx_count;
static void on_rx(const u8 *f, u32 len)
{
    memcpy(rx_last, f, len);
    rx_last_len = len;
    rx_count++;
}

static int find_call(int from, u32 cmd, const char *name)
{
    for (int i = from; i < ncalls; i++)
        if (calls[i].cmd == cmd && (!name || !strcmp(calls[i].name, name)))
            return i;
    return -1;
}

/* ---------- the driver's log ---------- */

static char *logbuf;
static size_t log_len, log_cap;

int host_printf(const char *fmt, ...)
{
    char line[2048];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(line, sizeof(line), fmt, ap);
    va_end(ap);
    if (n < 0)
        return n;
    size_t l = strlen(line);
    fputs(line, stdout);
    if (!logbuf) {
        log_cap = 16u << 20;
        logbuf = malloc(log_cap);
    }
    if (logbuf && log_len + l + 1 < log_cap) {
        memcpy(logbuf + log_len, line, l);
        log_len += l;
        logbuf[log_len] = 0;
    }
    return n;
}

static size_t log_mark(void)
{
    return log_len;
}

static bool log_has_since(size_t mark, const char *s)
{
    return logbuf && mark <= log_len && strstr(logbuf + mark, s);
}

static bool log_has(const char *s)
{
    return log_has_since(0, s);
}

static bool bytes_in(const u8 *hay, size_t n, const void *needle, size_t m)
{
    if (!hay || !m || m > n)
        return false;
    for (size_t i = 0; i + m <= n; i++)
        if (hay[i] == *(const u8 *)needle && !memcmp(hay + i, needle, m))
            return true;
    return false;
}

/* ---------- time: the m1n1 main loop (wlan_poll) for a while ---------- */

static void run_ms(u32 ms)
{
    while (ms--) {
        udelay(1000);
        brcm_poll();
        brcm_conn_poll();
    }
}

static bool run_until(size_t mark, const char *s, u32 max_ms)
{
    for (u32 i = 0; i < max_ms && !log_has_since(mark, s); i++)
        run_ms(1);
    return log_has_since(mark, s);
}

/* ---------- networks and access points ---------- */

#define CH1   0x1001
#define CH6   0x1006
#define CH11  0x100b
#define CH36  0xd024
#define CH44  0xd02c
#define CH100 0xd064
#define CH149 0xd095

static void set_ap(int i, const char *ssid, u8 last, u16 cs, s16 rssi, int sec, const char *pass,
                   const u8 *pmk)
{
    memset(&aps[i], 0, sizeof(aps[i]));
    aps[i].ssid = ssid;
    memcpy(aps[i].bssid, "\x02\x00\x00\x00\x00", 5);
    aps[i].bssid[5] = last;
    aps[i].chanspec = cs;
    aps[i].rssi = rssi;
    aps[i].sec = sec;
    aps[i].pass = pass;
    aps[i].pmk = pmk;
    if (i >= naps)
        naps = i + 1;
}

static struct brcm_net mknet(const char *ssid, const u8 *pmk, const char *pass)
{
    struct brcm_net n;
    memset(&n, 0, sizeof(n));
    n.ssid_len = strlen(ssid);
    memcpy(n.ssid, ssid, n.ssid_len);
    if (pmk)
        memcpy(n.pmk, pmk, 32);
    if (pass) {
        n.pass_len = strlen(pass);
        memcpy(n.pass, pass, n.pass_len);
    }
    return n;
}

/* leave the current network without the connection manager noticing (call after
   brcm_conn_set_networks, which puts it back to idle) */
static void drop_link(void)
{
    brcm_disassoc();
    cur_ap = NULL;
    for (int i = 0; i < 5; i++) {
        udelay(1000);
        brcm_poll();
    }
}

static u8 txf[128];
static int tx_ready(void)
{
    for (int i = 0; i < 3000; i++) {
        int r = brcm_tx(txf, 100);
        if (r != BRCM_TX_BUSY)
            return r;
        udelay(1000);
        brcm_poll();
    }
    return BRCM_TX_BUSY;
}

static void link_drop_event(u32 reason)
{
    cur_ap = NULL;
    queue_event(BRCM_E_DEAUTH_IND, 0, reason, 0);
    queue_event(BRCM_E_LINK, 0, 0, 0);
}

int main(void)
{
    /* ---- firmware console bounds (brcm.c console_init): header and buffer in BAR2 ---- */
    CHECK(brcm_console_fits(TCM_SIZE, 0x100, 0x200, 0x400));
    CHECK(brcm_console_fits(TCM_SIZE, TCM_SIZE - 20, TCM_SIZE - 0x10, 0x10));
    CHECK(!brcm_console_fits(TCM_SIZE, 0, 0x200, 0x400));               /* no console */
    CHECK(!brcm_console_fits(TCM_SIZE, TCM_SIZE - 8, 0x200, 0x400));    /* header past the end */
    CHECK(!brcm_console_fits(TCM_SIZE, 0x100, TCM_SIZE - 0x10, 0x20));  /* buffer past the end */
    CHECK(!brcm_console_fits(TCM_SIZE, 0x100, 0xffffff00u, 0x200));     /* wraps a u32 */
    CHECK(!brcm_console_fits(TCM_SIZE, 0x100, 0x200, 0));
    CHECK(!brcm_console_fits(0x400000, 0x100, 0x200, 0x100001));        /* over 1 MiB */
    CHECK(!brcm_console_fits(TCM_SIZE, 0xfffffff0u, 0x200, 0x400));

    /* firmware's shared area and ring info (brcmf_pcie_dhi_ringinfo) */
    p32(tcm, RINGINFO + 0, RINGMEM);
    p32(tcm, RINGINFO + 4, H2D_W);
    p32(tcm, RINGINFO + 8, H2D_R);
    p32(tcm, RINGINFO + 12, D2H_W);
    p32(tcm, RINGINFO + 16, D2H_R);
    p16(tcm, RINGINFO + 52, 40); /* max_flowrings */
    p16(tcm, RINGINFO + 54, 42); /* max_submissionrings */
    p16(tcm, RINGINFO + 56, 3);  /* max_completionrings */
    /* stale flowring indices: the driver must zero them before FLOW_RING_CREATE */
    p16(tcm, H2D_W + 8, 0x77);
    p16(tcm, H2D_R + 8, 0x77);
    brcm.tcm_size = TCM_SIZE;
    brcm.shared = SHARED;
    brcm.ring_info = RINGINFO;
    brcm.version = 7;
    brcm.flags = 7 | 0x10000000; /* HOSTRDY_DB1, mailbox data through the control ring */
    brcm.mb_via_ctl = true;
    brcm.max_rxbufpost = 64;
    memcpy(fw_mac, "\x00\x90\x4c\x01\x02\x03", 6);
    for (int i = 0; i < 32; i++)
        good_pmk[i] = 0x40 + i;
    /* the network of the single-network join tests (brcm_join) */
    naps = 1;
    aps[0].ssid = "TestNet";
    memcpy(aps[0].bssid, ap_mac, 6);
    aps[0].chanspec = 0xd024;
    aps[0].rssi = -47;
    aps[0].sec = AP_PSK;
    aps[0].pass = good_pass;
    aps[0].pmk = good_pmk;

    /* ---- rings ---- */
    CHECK(brcm_msgbuf_init() == 0);
    CHECK(hostready == 1 && doorbells > 0 && doorbells_before_hostready == 0);
    CHECK(g16(tcm, RINGMEM + 4) == 64 && g16(tcm, RINGMEM + 6) == 40);      /* control submit */
    CHECK(g16(tcm, RINGMEM + 16 + 6) == 32);                                /* rx post */
    CHECK(g16(tcm, RINGMEM + 32 + 6) == 24 && g16(tcm, RINGMEM + 48 + 6) == 24 &&
          g16(tcm, RINGMEM + 64 + 6) == 40); /* v7 completion item sizes */
    CHECK(g32(tcm, SHARED + 52) == 8 && g32(tcm, SHARED + 64) == 1024); /* scratch, ringupd */
    CHECK(n_rx == 64 && n_ev == 8 && n_io == 4);

    /* ---- dongle init ---- */
    static u8 clm[3000], txcap[100];
    for (u32 i = 0; i < sizeof(clm); i++)
        clm[i] = i * 7 + 3;
    struct brcm_fw_set fw;
    memset(&fw, 0, sizeof(fw));
    fw.clm = (u64)(uintptr_t)clm;
    fw.clm_len = sizeof(clm);
    fw.txcap = (u64)(uintptr_t)txcap;
    fw.txcap_len = sizeof(txcap);
    const u8 adt_mac[6] = {0x11, 0x22, 0x33, 0x44, 0x55, 0x66};
    memcpy(&fw.mac, adt_mac, 6);
    CHECK(brcm_dongle_init(&fw) == 0);
    CHECK(!memcmp(fw_mac, adt_mac, 6) && !memcmp(brcm_mac, adt_mac, 6));
    CHECK(clm_chunks == 3 && clm_flags[0] == 0x1002 && clm_flags[1] == 0x1000 &&
          clm_flags[2] == 0x1004);
    CHECK(clm_len_got == sizeof(clm) && !memcmp(clm_got, clm, sizeof(clm)));
    CHECK(txcap_chunks == 1 && txcap_flag == 0x1006);
    CHECK(event_mask_len == 27);
    static const u8 wanted[] = {0, 1, 3, 5, 6, 7, 9, 11, 12, 16, 19, 46, 54, 69};
    u8 expect_mask[32] = {0};
    for (u32 i = 0; i < sizeof(wanted); i++)
        expect_mask[wanted[i] / 8] |= 1 << (wanted[i] % 8);
    CHECK(!memcmp(event_mask, expect_mask, 27));
    CHECK(fw_is_up && pm_mode == 2 && infra == 1 && allmulti);
    /* order of brcmf_c_preinit_dcmds, then interface up */
    int a = find_call(0, 263, "cur_etheraddr"), b = find_call(a, 98, NULL),
        c = find_call(b, 263, "clmload"), d = find_call(c, 263, "txcapload"),
        e = find_call(d, 262, "ver"), f = find_call(e, 263, "mpc"),
        g = find_call(f, 263, "join_pref"), h = find_call(g, 263, "event_msgs_ext"),
        i = find_call(h, 2, NULL), j = find_call(i, 86, NULL);
    CHECK(a >= 0 && b > a && c > b && d > c && e > d && f > e && g > f && h > g && i > h && j > i);
    if (g >= 0)
        CHECK(calls[g].len == 8 && !memcmp(calls[g].data, "\x04\x02\x08\x01\x01\x02\x00\x00", 8));

    /* ---- ioctl channel across many wraps of the 64-entry control rings ---- */
    int ok = 0;
    for (int n = 0; n < 300; n++) {
        u32 v = 0;
        ok += brcm_iovar_int_get("mpc", &v) == 0 && v == 1;
    }
    CHECK(ok == 300);
    u32 v = 0;
    CHECK(brcm_iovar_int_get("no_such_iovar", &v) == -23);

    /* ---- WPA2-PSK join: wrong PMK, then the passphrase retry ---- */
    u8 bad_pmk[32];
    memset(bad_pmk, 0x55, sizeof(bad_pmk));
    int first = ncalls;
    CHECK(brcm_join((const u8 *)"TestNet", 7, bad_pmk, good_pass, strlen(good_pass)) == 0);
    CHECK(joins == 2 && pmk_flags == 1 && pmk_len == strlen(good_pass));
    /* cfg80211.c connect order: wpaie, wpa_auth, auth, wsec, mfp, wpa_auth, sup_wpa, PMK, join */
    int s0 = find_call(first, 263, "wpaie"), s1 = find_call(s0, 263, "wpa_auth"),
        s2 = find_call(s1, 263, "auth"), s3 = find_call(s2, 263, "wsec"),
        s4 = find_call(s3, 263, "mfp"), s5 = find_call(s4 + 1, 263, "wpa_auth"),
        s6 = find_call(s5, 263, "sup_wpa"), s7 = find_call(s6, 268, NULL),
        s8 = find_call(s7, 263, "join");
    CHECK(s0 >= 0 && s1 > s0 && s2 > s1 && s3 > s2 && s4 > s3 && s5 > s4 && s6 > s5 &&
          s7 > s6 && s8 > s7);
    if (s1 >= 0 && s5 >= 0 && s7 >= 0) {
        CHECK(g32(calls[s1].data, 0) == 0xc0 && g32(calls[s5].data, 0) == 0x80);
        CHECK(g16(calls[s7].data, 0) == 32 && g16(calls[s7].data, 2) == 0 &&
              !memcmp(calls[s7].data + 4, bad_pmk, 32));
    }
    if (s0 >= 0)
        CHECK(calls[s0].len == 22 && calls[s0].data[0] == 0x30 && calls[s0].data[1] == 20);
    /* brcmf_ext_join_params_v1_le, no channel: 4 + 36 + 20 + 16 */
    CHECK(last_join_len == 76);
    CHECK(g16(last_join, 0) == 1 && g32(last_join, 4) == 7 && !memcmp(last_join + 8, "TestNet", 7));
    CHECK(last_join[40] == 0 && g32(last_join, 44) == 0xffffffff && g32(last_join, 48) == 0xffffffff &&
          g32(last_join, 52) == 0xffffffff && g32(last_join, 56) == 0xffffffff);
    CHECK(g16(last_join, 60) == 1 && g16(last_join, 62) == 0 &&
          !memcmp(last_join + 64, "\xff\xff\xff\xff\xff\xff", 6) && g16(last_join, 70) == 0 &&
          g32(last_join, 72) == 0);
    const struct brcm_link *l = brcm_link_state();
    CHECK(l->link && l->keyed);

    /* the right PMK joins on the first attempt */
    CHECK(brcm_join((const u8 *)"TestNet", 7, good_pmk, good_pass, strlen(good_pass)) == 0);
    CHECK(joins == 3 && pmk_flags == 0);

    /* ---- TX through the flowring ---- */
    u8 frame[1514];
    memcpy(frame, ap_mac, 6);
    memcpy(frame + 6, adt_mac, 6);
    frame[12] = 0x08, frame[13] = 0x00;
    for (u32 n = 14; n < sizeof(frame); n++)
        frame[n] = n ^ 0x5a;
    CHECK(brcm_tx(frame, 60) == BRCM_TX_BUSY); /* first frame: flowring create, retry */
    CHECK(brcm_tx(frame, 60) == BRCM_TX_BUSY); /* still being created */
    brcm_poll();
    CHECK(flow_creates == 1);
    CHECK(brcm_tx(frame, 60) == 0);
    CHECK(tx_count == 1 && tx_seen_len == 60 && !memcmp(tx_seen, frame, 60));
    ok = 0;
    for (u32 n = 0; n < 700; n++) {
        frame[20] = n;
        u32 len = 60 + (n * 37) % 1454;
        ok += brcm_tx(frame, len) == 0 && tx_seen_len == len && !memcmp(tx_seen, frame, len);
        brcm_poll();
    }
    CHECK(ok == 700 && tx_count == 701 && l->tx_errors == 0);
    /* flow control: without TX completions the 128 TX buffers run out -> busy, not drop */
    int sent = 0, busy = 0;
    for (int n = 0; n < 200; n++) {
        int r = brcm_tx(frame, 100);
        sent += r == 0;
        busy += r == BRCM_TX_BUSY;
    }
    CHECK(sent == 128 && busy == 72 && l->tx_dropped == 0);
    brcm_poll(); /* the TX statuses free them */
    CHECK(brcm_tx(frame, 100) == 0);
    brcm_poll();

    /* ---- RX ---- */
    brcm_set_callbacks(on_rx, NULL);
    inject_rx(frame, 98, 0, 1); /* 802.3 */
    brcm_poll();
    CHECK(rx_count == 1 && rx_last_len == 98 && !memcmp(rx_last, frame, 98));
    inject_rx(frame + 1, 70, 6, 0); /* flags 0 and an explicit data offset: still 802.3 */
    brcm_poll();
    CHECK(rx_count == 2 && rx_last_len == 70 && !memcmp(rx_last, frame + 1, 70));
    inject_rx(frame, 64, 0, 2); /* 802.11 (monitor) frame: dropped */
    brcm_poll();
    CHECK(rx_count == 2 && l->rx_dropped == 1);
    ok = 0;
    for (int round = 0; round < 40; round++) { /* 1600 frames: rx post and complete wrap */
        for (int k = 0; k < 40; k++) {
            frame[30] = round, frame[31] = k;
            inject_rx(frame, 200, 0, 1);
        }
        u32 before = rx_count;
        brcm_poll();
        ok += rx_count == before + 40 && rx_last[30] == round && rx_last[31] == 39;
        udelay(10); /* the dongle takes the reposted buffers */
    }
    CHECK(ok == 40 && n_rx == 64);

    /* ---- D2H mailbox data through the control ring: deep sleep request -> ack ---- */
    d2h_mailbox(0x2);
    brcm_poll();
    udelay(10);
    CHECK(h2d_mb_ds_ack == 1);

    /* ---- link loss ---- */
    queue_event(BRCM_E_DEAUTH_IND, 0, 7, 0);
    udelay(10);
    brcm_poll();
    CHECK(!l->link && !l->keyed && l->last_reason == 7);
    CHECK(brcm_tx(frame, 60) == -1);
    /* like brcmf_proto_delete_peer: the STA flowring goes with the link ... */
    udelay(10);
    brcm_poll();
    CHECK(flow_deletes == 1);
    /* ... and comes back with the next frame after a new join */
    CHECK(brcm_join((const u8 *)"TestNet", 7, good_pmk, good_pass, strlen(good_pass)) == 0);
    CHECK(brcm_tx(frame, 60) == BRCM_TX_BUSY);
    brcm_poll();
    CHECK(flow_creates == 2);
    u32 before_tx = tx_count;
    CHECK(brcm_tx(frame, 60) == 0 && tx_count == before_tx + 1);


    /* ================ brcm_conn.c against simulated access points ================ */
    {
        /* fake test passwords and keys only */
        static const char pw_home[] = "home-test-pass-1", pw_office[] = "office-test-pass-2",
                          pw_loft[] = "loft-test-pass-3", pw_attic[] = "attic-test-pass-4",
                          pw_corp[] = "corp-test-pass-5", pw_wrong[] = "wrong-test-pass-6";
        static u8 pmk_home[32], pmk_office[32], pmk_attic[32], pmk_none[32];
        for (int n = 0; n < 32; n++) {
            pmk_home[n] = 0xa0 + n;
            pmk_office[n] = 0x10 + n;
            pmk_attic[n] = 0x70 + n;
            pmk_none[n] = 0xee;
        }
        memcpy(txf, ap_mac, 6);
        memcpy(txf + 6, adt_mac, 6);
        txf[12] = 0x08;

        /* ---- capabilities (feature.c): cap string, mfp, sup_wpa, scan_ver ---- */
        CHECK(find_call(0, 262, "cap") >= 0 && find_call(0, 262, "scan_ver") >= 0);
        CHECK(brcm_caps()->sae && brcm_caps()->mfp && brcm_caps()->fwsup &&
              brcm_caps()->scan_ver == 3);
        CHECK(log_has("wlan: firmware security: WPA3-SAE yes, PMF (802.11w) yes, firmware "
                      "supplicant yes, scan interface v3\n"));

        /* ---- one round: escan v3, the strongest saved network, WPA3-SAE (transition) ---- */
        naps = 0;
        set_ap(0, "HomeNet", 1, CH36, -60, AP_TRANS, pw_home, pmk_home);
        set_ap(1, "HomeNet", 2, CH6, -55, AP_TRANS, pw_home, pmk_home); /* 5 GHz +8 dB wins */
        set_ap(2, "OfficeNet", 3, CH11, -70, AP_PSK, pw_office, pmk_office);
        set_ap(3, "Cafe", 4, CH1, -40, AP_OPEN, NULL, NULL);
        set_ap(4, "Corp", 5, CH44, -45, AP_ENT, NULL, NULL);
        set_ap(5, "Attic", 6, CH149, -80, AP_PSK, pw_attic, pmk_attic);
        aps[5].hidden = 1;
        set_ap(6, "Ghost", 9, CH6, -85, AP_PSK, NULL, NULL);
        aps[6].hidden = 2;
        /* the same network on 6 GHz, strongest of all: not joinable here (no SAE-H2E) */
        set_ap(7, "HomeNet", 11, 0x9025, -40, AP_SAE, pw_home, NULL);
        struct brcm_net nets[4] = {mknet("HomeNet", pmk_home, pw_home),
                                   mknet("OfficeNet", pmk_office, pw_office),
                                   mknet("Corp", pmk_none, pw_corp),
                                   mknet("Attic", pmk_attic, pw_attic)};
        brcm_conn_set_networks(nets, 4);
        drop_link();
        size_t m = log_mark();
        int j0 = njlog, e0 = escans;
        CHECK(brcm_conn_connect(60000) == 0);
        CHECK(escans == e0 + 1 && escan_ver_got == 3 && escan_nssid == 5);
        CHECK(!strcmp(escan_ssids[1], "HomeNet") && !strcmp(escan_ssids[4], "Attic"));
        CHECK(mpc == 1); /* power saving back on after the scan */
        CHECK(njlog == j0 + 1);
        const struct join_rec *jr = &jlog[j0];
        CHECK(!strcmp(jr->ssid, "HomeNet") && jr->wpa_auth == 0x40000 && jr->auth == 3 &&
              jr->mfp == 1 && jr->wpaie_len == 0 && jr->wsec == 4 && jr->key_src == 1 &&
              jr->pmk_flags == 1 && jr->result == 0);
        CHECK(jr->nchan == 1 && jr->chanspec == CH36 && jr->bssid[5] == 1);
        CHECK(log_has("wlan: 4 saved network(s): \"HomeNet\" \"OfficeNet\" \"Corp\" \"Attic\"\n"));
        CHECK(log_has_since(m, "wlan: scan: 8 access points (1 hidden)\n"));
        CHECK(log_has_since(m, "wlan: scan: \"HomeNet\" -60 dBm on channel 36 (5 GHz), WPA2/WPA3 "
                               "transition, 3 access point(s)\n"));
        CHECK(log_has_since(m, "wlan: scan: \"OfficeNet\" -70 dBm on channel 11 (2.4 GHz), "
                               "WPA2-PSK, 1 access point(s)\n"));
        CHECK(log_has_since(m, "wlan: scan: \"Corp\" skipped: enterprise / 802.1X (not supported)\n"));
        CHECK(log_has_since(m, "wlan: scan: \"Attic\" -80 dBm on channel 149 (5 GHz), WPA2-PSK, "
                               "1 access point(s)\n")); /* hidden: found by the directed probe */
        CHECK(log_has_since(m, "wlan: joining \"HomeNet\" (WPA3-SAE, firmware supplicant) at "
                               "02:00:00:00:00:01, channel 36 (5 GHz), -60 dBm\n"));
        CHECK(log_has_since(m, "wlan: CONNECTED to 02:00:00:00:00:01, RSSI -60 dBm"));
        CHECK(log_has_since(m, "\"HomeNet\" WPA3-SAE, channel 36 (5 GHz)\n"));
        const struct brcm_quality *q = brcm_conn_quality();
        CHECK(q->valid && q->rssi == -60 && q->rate_kbps == 433000 && q->chanspec == CH36 &&
              q->reconnects == 0);
        CHECK(log_has_since(m, "wlan: signal: RSSI -60 dBm, rate 433.0 Mbit/s, channel 36 (5 GHz), "
                               "0 reconnect(s)\n"));

        /* ---- transition network whose SAE fails: WPA2-PSK on the same BSS ---- */
        aps[0].sae_fails = aps[1].sae_fails = true;
        brcm_conn_set_networks(nets, 1);
        drop_link();
        m = log_mark();
        j0 = njlog;
        CHECK(brcm_conn_connect(60000) == 0);
        CHECK(njlog == j0 + 2 && jlog[j0].wpa_auth == 0x40000 && jlog[j0].result == 2);
        jr = &jlog[j0 + 1];
        CHECK(jr->wpa_auth == 0x80 && jr->auth == 0 && jr->mfp == 0 && jr->wpaie_len == 22 &&
              jr->pmk_flags == 0 && jr->bssid[5] == 1 && jr->chanspec == CH36 && jr->result == 0);
        CHECK(log_has_since(m, "wlan: join \"HomeNet\" (WPA3-SAE) failed: SAE authentication "
                               "failed (wrong password?)"));
        CHECK(log_has_since(m, "wlan: WPA3 (SAE) did not work on \"HomeNet\"; falling back to "
                               "WPA2-PSK (transition network)\n"));
        CHECK(log_has_since(m, "\"HomeNet\" WPA2-PSK, channel 36 (5 GHz)\n"));
        aps[0].sae_fails = aps[1].sae_fails = false;

        /* ---- WPA3-only: wrong password, then the sae_password iovar fallback ---- */
        naps = 0;
        set_ap(0, "Loft", 7, CH44, -50, AP_SAE, pw_loft, NULL);
        struct brcm_net loft = mknet("Loft", pmk_none, pw_wrong);
        brcm_conn_set_networks(&loft, 1);
        drop_link();
        m = log_mark();
        j0 = njlog;
        CHECK(brcm_conn_connect(60000) == -1);
        CHECK(njlog == j0 + 1 && jlog[j0].wpa_auth == 0x40000 && jlog[j0].mfp == 2 &&
              jlog[j0].result == 2);
        CHECK(log_has_since(m, "wlan: scan: \"Loft\" -50 dBm on channel 44 (5 GHz), WPA3-SAE, 1 "
                               "access point(s)\n"));
        CHECK(log_has_since(m, "wlan: join \"Loft\" (WPA3-SAE) failed: SAE authentication failed "
                               "(wrong password?) (SET_SSID status 1, auth status 1"));
        CHECK(log_has_since(m, "wlan: no saved network joined (round 1); next scan in 5 s\n"));
        loft = mknet("Loft", pmk_none, pw_loft);
        refuse_wsec_passphrase = true;
        brcm_conn_set_networks(&loft, 1);
        m = log_mark();
        j0 = njlog;
        CHECK(brcm_conn_connect(60000) == 0);
        CHECK(njlog == j0 + 1 && jlog[j0].key_src == 2 && jlog[j0].mfp == 2 && jlog[j0].result == 0);
        CHECK(sae_pw_len == strlen(pw_loft));
        CHECK(log_has_since(m, "wlan: SAE password through WSEC_PMK refused (-23); sae_password "
                               "iovar: OK\n"));
        { /* the firmware echoed the password in its responses: no copy stays behind */
            u32 rl = 0;
            const u8 *rc = brcm_test_ioctl_resp(&rl);
            CHECK(!bytes_in(map_va, map_len, pw_loft, strlen(pw_loft)));
            CHECK(!bytes_in(rc, rl, pw_loft, strlen(pw_loft)));
        }
        refuse_wsec_passphrase = false;
        memset(sae_pw, 0, sizeof(sae_pw));

        /* ---- firmware without SAE: WPA3-only skipped, transition joined with WPA2-PSK ---- */
        static char saved_cap[sizeof(fake_cap)];
        memcpy(saved_cap, fake_cap, sizeof(fake_cap));
        strcpy(fake_cap, "ap sta wme 802.11d 802.11h mfp idsup\n");
        struct brcm_fw_set fw2;
        memset(&fw2, 0, sizeof(fw2));
        memcpy(&fw2.mac, adt_mac, 6);
        naps = 0;
        set_ap(0, "Loft", 7, CH44, -50, AP_SAE, pw_loft, NULL);
        set_ap(1, "HomeNet", 1, CH36, -60, AP_TRANS, pw_home, pmk_home);
        struct brcm_net two[2] = {mknet("Loft", pmk_none, pw_loft), nets[0]};
        brcm_conn_set_networks(two, 2);
        drop_link();
        m = log_mark();
        CHECK(brcm_dongle_init(&fw2) == 0);
        CHECK(!brcm_caps()->sae);
        CHECK(log_has_since(m, "wlan: firmware security: WPA3-SAE no, PMF (802.11w) yes, firmware "
                               "supplicant yes, scan interface v3\n"));
        j0 = njlog;
        CHECK(brcm_conn_connect(60000) == 0);
        CHECK(log_has_since(m, "wlan: scan: \"Loft\" skipped: WPA3-only, and this firmware has no "
                               "SAE\n"));
        CHECK(njlog == j0 + 1 && !strcmp(jlog[j0].ssid, "HomeNet") && jlog[j0].wpa_auth == 0x80 &&
              jlog[j0].result == 0);
        memcpy(fake_cap, saved_cap, sizeof(fake_cap));
        brcm_conn_set_networks(two, 0);
        drop_link();
        CHECK(brcm_dongle_init(&fw2) == 0 && brcm_caps()->sae);

        /* ---- 802.11r: a network with FT-PSK as its only AKM cannot be joined with the plain
           PSK RSN element and wpa_auth sent here (the AP refuses the AKM): skipped, no join
           tried; a network with FT-PSK next to PSK is joined with plain WPA2-PSK ---- */
        naps = 0;
        set_ap(0, "FastOnly", 12, CH44, -45, AP_FT_PSK, pw_office, pmk_office);
        set_ap(1, "FastMixed", 13, CH36, -60, AP_PSK_FT, pw_home, pmk_home);
        struct brcm_net ftn[2] = {mknet("FastOnly", pmk_office, pw_office),
                                  mknet("FastMixed", pmk_home, pw_home)};
        brcm_conn_set_networks(ftn, 2);
        drop_link();
        m = log_mark();
        j0 = njlog;
        CHECK(brcm_conn_connect(60000) == 0);
        CHECK(log_has_since(m, "wlan: scan: \"FastOnly\" skipped: 802.11r (FT) only (not "
                               "supported)\n"));
        CHECK(log_has_since(m, "wlan: scan: \"FastMixed\" -60 dBm on channel 36 (5 GHz), "
                               "WPA2-PSK, 1 access point(s)\n"));
        CHECK(njlog == j0 + 1 && !strcmp(jlog[j0].ssid, "FastMixed") &&
              jlog[j0].wpa_auth == 0x80 && jlog[j0].result == 0);
        brcm_conn_set_networks(ftn, 0);
        drop_link();

        /* ---- escan v1 fallback; networks the scan does not see: joins by name ---- */
        escan_max_ver = 1;
        naps = 0;
        set_ap(0, "Cellar", 8, CH100, -65, AP_PSK, pw_office, pmk_office); /* DFS */
        aps[0].noscan = true;
        set_ap(1, "Vault", 10, CH36, -58, AP_SAE, pw_loft, NULL);
        aps[1].noscan = true;
        aps[1].hidden = 1;
        struct brcm_net blind[2] = {mknet("Cellar", pmk_office, pw_office),
                                    mknet("Vault", pmk_none, pw_loft)};
        brcm_conn_set_networks(blind, 2);
        drop_link();
        m = log_mark();
        j0 = njlog;
        e0 = escans;
        CHECK(brcm_conn_connect(60000) == 0);
        CHECK(escans == e0 + 2 && escan_ver_got == 1);
        CHECK(log_has_since(m, "wlan: escan v3 refused (-37), trying v1\n"));
        CHECK(log_has_since(m, "wlan: scan: 0 access points (0 hidden)\n"));
        CHECK(log_has_since(m, "wlan: scan: \"Cellar\" not seen (out of range, hidden, or 6 GHz "
                               "only); trying a direct join\n"));
        CHECK(log_has_since(m, "wlan: joining \"Cellar\" (WPA2-PSK, firmware supplicant) by name, "
                               "all channels\n"));
        CHECK(njlog == j0 + 1 && jlog[j0].nchan == 0 && jlog[j0].result == 0 &&
              !memcmp(jlog[j0].bssid, "\xff\xff\xff\xff\xff\xff", 6));
        CHECK(log_has_since(m, "\"Cellar\" WPA2-PSK, channel 100 (5 GHz, DFS)\n"));
        /* a hidden WPA3-only network: WPA2 by name is not found, then SAE by name */
        aps[0].off = true;
        brcm_conn_set_networks(blind, 2);
        drop_link();
        m = log_mark();
        j0 = njlog;
        e0 = escans;
        CHECK(brcm_conn_connect(60000) == 0);
        CHECK(escans == e0 + 1 && escan_ver_got == 1); /* v1 remembered */
        CHECK(njlog == j0 + 4);
        CHECK(jlog[j0].result == 1 && jlog[j0 + 1].wpa_auth == 0x40000 && jlog[j0 + 1].result == 1);
        CHECK(!strcmp(jlog[j0 + 2].ssid, "Vault") && jlog[j0 + 2].result == 1);
        CHECK(jlog[j0 + 3].wpa_auth == 0x40000 && jlog[j0 + 3].mfp == 1 && jlog[j0 + 3].result == 0);
        CHECK(log_has_since(m, "wlan: \"Cellar\" was not found with WPA2-PSK\n"));
        CHECK(!log_has_since(m, "retrying with the passphrase"));
        CHECK(log_has_since(m, "\"Vault\" WPA3-SAE, channel 36 (5 GHz)\n"));
        escan_max_ver = 4;

        /* ---- a malformed escan result (buflen under the 12-byte header) is dropped: the
           "buflen - 12" bound used to wrap and the IE walk ran off the event buffer ---- */
        naps = 0;
        set_ap(0, "HomeNet", 1, CH36, -60, AP_TRANS, pw_home, pmk_home);
        escan_inject_bad = true;
        brcm_conn_set_networks(nets, 1);
        drop_link();
        m = log_mark();
        CHECK(brcm_conn_connect(60000) == 0);
        escan_inject_bad = false;
        CHECK(log_has_since(m, "wlan: scan: 1 access points (0 hidden)\n"));
        {
            u32 nres = 0;
            const struct brcm_bss *res = brcm_escan_results(&nres);
            for (u32 k = 0; k < nres; k++)
                CHECK(res[k].bssid[5] != 0xee);
        }

        /* ---- every saved network in range gets its attempts: two strong transition
           networks with a wrong stored password (3 attempts each: SAE, PSK, passphrase)
           used to fill the 6-attempt plan, so the weaker third one was never tried, in
           any round ---- */
        naps = 0;
        set_ap(0, "Strong1", 21, CH36, -40, AP_TRANS, pw_home, pmk_home);
        set_ap(1, "Strong2", 22, CH44, -45, AP_TRANS, pw_office, pmk_office);
        set_ap(2, "Weak3", 23, CH6, -75, AP_PSK, pw_attic, pmk_attic);
        {
            struct brcm_net three[3] = {mknet("Strong1", pmk_none, pw_wrong),
                                        mknet("Strong2", pmk_none, pw_wrong),
                                        mknet("Weak3", pmk_attic, pw_attic)};
            brcm_conn_set_networks(three, 3);
            drop_link();
            m = log_mark();
            j0 = njlog;
            CHECK(brcm_conn_connect(120000) == 0);
            CHECK(njlog == j0 + 7 && !strcmp(jlog[j0 + 6].ssid, "Weak3") &&
                  jlog[j0 + 6].result == 0);
            CHECK(log_has_since(m, "\"Weak3\" WPA2-PSK, channel 6 (2.4 GHz)\n"));
        }

        /* ---- link loss: 2 s grace, rounds with 5 s / 10 s pauses, reconnect ---- */
        naps = 0;
        set_ap(0, "HomeNet", 1, CH36, -60, AP_TRANS, pw_home, pmk_home);
        brcm_conn_set_networks(nets, 1);
        drop_link();
        CHECK(brcm_conn_connect(60000) == 0);
        CHECK(tx_ready() == 0);
        m = log_mark();
        e0 = escans;
        aps[0].off = true;
        link_drop_event(7);
        CHECK(run_until(m, "wlan: link lost (reason 7); reconnecting unless the firmware gets it "
                           "back within 2 s\n", 50));
        run_ms(1900);
        CHECK(escans == e0); /* the grace time: no scan yet */
        CHECK(run_until(m, "wlan: no saved network joined (round 1); next scan in 5 s\n", 3000));
        CHECK(escans == e0 + 1);
        CHECK(log_has_since(m, "wlan: join \"HomeNet\" (WPA2-PSK) failed: not found"));
        run_ms(4900);
        CHECK(escans == e0 + 1);
        CHECK(run_until(m, "wlan: no saved network joined (round 2); next scan in 10 s\n", 2000));
        CHECK(escans == e0 + 2);
        run_ms(9000);
        CHECK(escans == e0 + 2);
        aps[0].off = false;
        CHECK(run_until(m, "wlan: reconnected (1 so far)\n", 3000));
        CHECK(escans == e0 + 3 && brcm_conn_quality()->reconnects == 1);

        /* ---- the firmware gets the link back by itself (roam): no new join ---- */
        m = log_mark();
        j0 = njlog;
        queue_event(BRCM_E_LINK, 0, 0, 0);
        run_ms(500);
        CHECK(log_has_since(m, "wlan: link lost (reason"));
        queue_event(BRCM_E_ROAM, 0, 0, 0);
        queue_event(BRCM_E_LINK, 0, 0, 1);
        queue_event(BRCM_E_PSK_SUP, 6, 0, 0);
        CHECK(run_until(m, "wlan: link back without a new join (firmware roam)\n", 100));
        run_ms(3000);
        CHECK(njlog == j0 && brcm_conn_quality()->reconnects == 1);

        /* ---- the firmware gets the link back after the grace time, during the pause
           between rounds: that link is kept, the next round does not tear it down ---- */
        m = log_mark();
        e0 = escans;
        aps[0].off = true;
        link_drop_event(7);
        CHECK(run_until(m, "wlan: no saved network joined (round 1); next scan in 5 s\n", 3000));
        CHECK(escans == e0 + 1);
        m = log_mark();
        j0 = njlog;
        aps[0].off = false;
        cur_ap = &aps[0];
        queue_event(BRCM_E_ROAM, 0, 0, 0);
        queue_event(BRCM_E_LINK, 0, 0, 1);
        queue_event(BRCM_E_PSK_SUP, 6, 0, 0);
        CHECK(run_until(m, "wlan: link back without a new join (firmware roam)\n", 100));
        run_ms(12000);
        CHECK(escans == e0 + 1 && njlog == j0 && !log_has_since(m, "wlan: joining"));
        CHECK(brcm_conn_quality()->reconnects == 1 && brcm_conn_quality()->valid);

        /* ---- late FLOW_RING_DELETE_CMPLT after the 1 s recreate ---- */
        CHECK(tx_ready() == 0);
        int creates0 = flow_creates;
        hold_txstatus = true;
        int okc = 0;
        for (int n = 0; n < 40; n++)
            okc += brcm_tx(txf, 100) == 0;
        CHECK(okc == 40 && n_held == 40);
        hold_delete = true;
        m = log_mark();
        link_drop_event(4);
        CHECK(run_until(m, "wlan: reconnected (2 so far)\n", 4000));
        CHECK(held_deletes == 1 && n_held == 0); /* the old ring and its frames are gone */
        CHECK(brcm_tx(txf, 100) == BRCM_TX_BUSY);
        CHECK(log_has_since(m, "wlan: TX flowring delete not answered in 1 s; recreating as ring "));
        brcm_poll();
        CHECK(flow_creates == creates0 + 1 && flow_creates >= 2 && flow_creates <= 16 &&
              flow_addr[flow_creates - 1] != flow_addr[flow_creates - 2]); /* other ring memory */
        /* and another ring id: the firmware still owns the one being deleted (Linux never
           reuses a flowring id before its delete completion); its indices stay untouched */
        CHECK(flow_ids[flow_creates - 1] != flow_ids[flow_creates - 2]);
        CHECK(busy_ring_idx_writes == 0 && !log_has_since(m, "refused"));
        okc = 0;
        for (int n = 0; n < 30; n++)
            okc += brcm_tx(txf, 100) == 0;
        CHECK(okc == 30 && n_held == 30);
        release_held_deletes(); /* the answer for the old ring arrives now */
        brcm_poll();
        CHECK(log_has_since(m, "wlan: late TX flowring "));
        CHECK(log_has_since(m, "40 old buffers freed, current ring kept\n"));
        /* the new ring stays open and its 30 frames stay in flight: 98 more fit, no new ring */
        int sent2 = 0, busy2 = 0;
        for (int n = 0; n < 150; n++) {
            int r = brcm_tx(txf, 100);
            sent2 += r == 0;
            busy2 += r == BRCM_TX_BUSY;
        }
        CHECK(sent2 == 98 && busy2 == 52 && flow_creates == creates0 + 1);
        hold_txstatus = false;
        release_held_tx();
        brcm_poll();
        CHECK(brcm_tx(txf, 100) == 0 && brcm_link_state()->tx_dropped == 0);

        /* ---- a delete never answered: buffers reclaimed after 5 s, late answer ignored ---- */
        brcm_poll();
        hold_txstatus = true;
        okc = 0;
        for (int n = 0; n < 10; n++)
            okc += brcm_tx(txf, 100) == 0;
        CHECK(okc == 10);
        m = log_mark();
        link_drop_event(4);
        CHECK(run_until(m, "wlan: reconnected (3 so far)\n", 4000));
        CHECK(run_until(m, "not answered in 5000 ms; 10 buffers reclaimed\n", 4000));
        hold_txstatus = false;
        release_held_deletes();
        brcm_poll();
        CHECK(log_has_since(m, "delete completion without a delete: ignored\n"));
        hold_delete = false;
        CHECK(tx_ready() == 0);

        /* ---- link quality: sampled every 10 s, logged every 60 s ---- */
        m = log_mark();
        aps[0].rssi = -80;
        run_ms(61000);
        CHECK(brcm_conn_quality()->rssi == -80 && brcm_conn_quality()->valid);
        CHECK(log_has_since(m, "wlan: signal: RSSI -80 dBm (weak), rate 433.0 Mbit/s, channel 36 "
                               "(5 GHz), 3 reconnect(s)\n"));

        /* ---- the firmware completes a deleted ring's frames after the delete completion
           (it flushes them; Linux msgbuf.c): those late TX statuses must not free the
           buffers the next ring has reused and the chip still reads ---- */
        brcm_poll();
        hold_txstatus = true;
        late_flush = true;
        okc = 0;
        for (int n = 0; n < 40; n++)
            okc += brcm_tx(txf, 100) == 0;
        CHECK(okc == 40 && n_held == 40);
        m = log_mark();
        int creates1 = flow_creates;
        link_drop_event(4);
        CHECK(run_until(m, "wlan: reconnected (", 4000));
        CHECK(log_has_since(m, " deleted (status 0)\n"));
        CHECK(n_held == 40); /* the old ring's frames: flushed, statuses still to come */
        CHECK(tx_ready() == 0 && flow_creates == creates1 + 1);
        int sent3 = 1;
        for (int n = 0; n < 200 && brcm_tx(txf, 100) == 0; n++)
            sent3++;
        CHECK(sent3 == 128); /* every TX buffer, the old ring's included, on the new ring */
        CHECK(release_flushed_tx() == 40);
        brcm_poll();
        CHECK(brcm_tx(txf, 100) == BRCM_TX_BUSY); /* all 128 still the chip's */
        CHECK(reused_in_flight == 0);
        hold_txstatus = false;
        late_flush = false;
        release_held_tx();
        brcm_poll();
        CHECK(tx_ready() == 0 && reused_in_flight == 0);

        /* ---- standalone boot (wifi=on): the join starts without waiting and runs from
           brcm_conn_poll (wlan_poll while Windows boots) ---- */
        aps[0].rssi = -60;
        brcm_conn_set_networks(nets, 1);
        drop_link();
        m = log_mark();
        e0 = escans;
        j0 = njlog;
        CHECK(brcm_conn_start() == 0);
        CHECK(escans == e0 && njlog == j0); /* nothing happens before the first poll */
        CHECK(log_has_since(m, "wlan: joining in the background (scan, then the strongest saved "
                               "network)\n"));
        CHECK(run_until(m, "wlan: CONNECTED to 02:00:00:00:00:01", 20000));
        CHECK(escans == e0 + 1 && brcm_conn_quality()->valid);
        CHECK(brcm_conn_start() == 0 && escans == e0 + 1); /* already connected: no new round */
        brcm_conn_set_networks(nets, 0);
        m = log_mark();
        CHECK(brcm_conn_start() == -1 && log_has_since(m, "wlan: no saved network, not joining\n"));
        brcm_conn_set_networks(nets, 1);
        CHECK(brcm_conn_connect(60000) == 0);

        /* ---- no password or key in the log or left in DMA memory ---- */
        const char *secrets[] = {pw_home, pw_office, pw_loft, pw_attic, pw_corp, pw_wrong, good_pass};
        for (u32 n = 0; n < ARRAY_SIZE(secrets); n++) {
            CHECK(!strstr(logbuf, secrets[n]));
            CHECK(!bytes_in(map_va, map_len, secrets[n], strlen(secrets[n])));
        }
        const u8 *keys[] = {pmk_home, pmk_office, pmk_attic, good_pmk};
        for (u32 n = 0; n < ARRAY_SIZE(keys); n++) {
            CHECK(!bytes_in((const u8 *)logbuf, log_len, keys[n], 32));
            CHECK(!bytes_in(map_va, map_len, keys[n], 32));
        }
        /* nor in the driver's copy of the last ioctl response (the firmware echoed them) */
        u32 rl = 0;
        const u8 *resp_copy = brcm_test_ioctl_resp(&rl);
        for (u32 n = 0; n < ARRAY_SIZE(secrets); n++)
            CHECK(!bytes_in(resp_copy, rl, secrets[n], strlen(secrets[n])));
        for (u32 n = 0; n < ARRAY_SIZE(keys); n++)
            CHECK(!bytes_in(resp_copy, rl, keys[n], 32));
        printf("conn tests done\n");
    }

    CHECK(unaligned_syncs == 0 && reused_in_flight == 0 && busy_ring_idx_writes == 0);
    if (failures) {
        printf("%d failures\n", failures);
        return 1;
    }
    printf("all tests passed\n");
    return 0;
}
