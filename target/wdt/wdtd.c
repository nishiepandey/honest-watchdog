/* wdtd — QNX 8.0 hardware watchdog driver + resource manager (/dev/wdt0).
 *
 * Backends:
 *   esb   Intel 6300ESB watchdog (PCI 8086:25ab), found through pci-server
 *         (libpci), BAR0 mapped with mmap_device_memory(). QEMU emulates
 *         this part with `-device i6300esb`; its timeout resets the machine.
 *   ib700 iBASE IB700 ISA watchdog (I/O ports 0x441/0x443), fallback.
 *
 * Contract (see include/honestwd.h):
 *   DCMD_HW_WDT_START  arm with a timeout; the opener becomes the only owner.
 *   DCMD_HW_WDT_KICK   reload; accepted from the owner's open only.
 *   DCMD_HW_WDT_STATUS backend, armed, timeout, boot cause, counters.
 * There is deliberately no STOP: once armed, if the owner dies or closes,
 * nobody else can feed the dog and the hardware resets the machine.
 *
 * Usage: wdtd [-b esb|ib700] [-v]      (run as root; needs I/O + phys mem abilities)
 */
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>
#include <sched.h>
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/mman.h>
#include <sys/neutrino.h>
#include <hw/inout.h>
#include <pci/pci.h>
#include "../../include/honestwd.h"

/* ---- i6300ESB registers (Intel 6300ESB datasheet, watchdog function) ---- */
#define ESB_VID 0x8086
#define ESB_DID 0x25ab
#define ESB_CONFIG_REG 0x60         /* PCI config, 16-bit */
#define ESB_LOCK_REG   0x68         /* PCI config, 8-bit  */
#define ESB_TIMER1_REG 0x00         /* MMIO, 32-bit preload, stage 1 */
#define ESB_TIMER2_REG 0x04         /* MMIO, 32-bit preload, stage 2 */
#define ESB_RELOAD_REG 0x0c         /* MMIO, 16-bit */
#define ESB_WDT_ENABLE  (1u << 1)   /* lock reg */
#define ESB_WDT_LOCK    (1u << 0)   /* lock reg: no way out */
#define ESB_WDT_TIMEOUT (1u << 9)   /* reload reg: previous timeout flag */
#define ESB_WDT_RELOAD  (1u << 8)   /* reload reg: kick */
#define ESB_UNLOCK1 0x80
#define ESB_UNLOCK2 0x86
/* Config 0x0003: bit5=0 enable reset output, bit2=0 ~1 kHz prescale (PCI clk / 2^15),
 * bits1:0=11 no stage-1 interrupt. One preload count ~= 2^15 * 30 ns = 0.983 ms. */
#define ESB_CONFIG_VAL 0x0003
#define ESB_NS_PER_COUNT 983040ull

/* ---- ib700 ports ---- */
#define IB700_START 0x443
#define IB700_STOP  0x441

static struct {
    int backend;
    int verbose;
    /* esb */
    pci_devhdl_t hdl;
    pci_bdf_t bdf;
    volatile uint8_t *mmio;
    /* ib700 */
    uintptr_t io_start, io_stop;
    /* state */
    hw_wdt_status_t st;
    iofunc_ocb_t *owner_ocb;
    int locked_at_start;
} g;

static uint64_t mono_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void logf_(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    printf("[wdtd %10.3f] ", mono_ns() / 1e9);
    vprintf(fmt, ap);
    putchar('\n');
    fflush(stdout);
    va_end(ap);
}

/* ---------------- PCI configuration cycles of an exact width ----------------
 * The 6300ESB latches its WDT lock register (0x68) only on an 8-bit config
 * write and its config register (0x60) only on a 16-bit one. Measured on the
 * QEMU target: a write through pci_device_cfg_wr8() read back correctly but
 * did not arm the timer (no reset 40 s after the last kick), i.e. it did not
 * arrive as a 1-byte cycle. So these two registers are written with an
 * explicit configuration-mechanism-#1 cycle (CF8/CFC) of the right width.
 * pci-server remains the owner of the device; we only issue these two cycles. */
static uintptr_t cf8_port, cfc_port;
static void cfg_select(unsigned off)
{
    unsigned bus = (g.bdf >> 8) & 0xff, dev = (g.bdf >> 3) & 0x1f, fn = g.bdf & 7;
    out32(cf8_port, 0x80000000u | (bus << 16) | (dev << 11) | (fn << 8) | (off & 0xfc));
}
static void cfg_out8(unsigned off, uint8_t v)  { cfg_select(off); out8(cfc_port + (off & 3), v); }
static void cfg_out16(unsigned off, uint16_t v) { cfg_select(off); out16(cfc_port + (off & 2), v); }
static uint8_t cfg_in8(unsigned off) { cfg_select(off); return in8(cfc_port + (off & 3)); }

/* ---------------- i6300ESB ---------------- */
static inline void esb_w16(unsigned off, uint16_t v) { *(volatile uint16_t *)(g.mmio + off) = v; }
static inline uint16_t esb_r16(unsigned off) { return *(volatile uint16_t *)(g.mmio + off); }
static inline void esb_w32(unsigned off, uint32_t v) { *(volatile uint32_t *)(g.mmio + off) = v; }
static void esb_unlock(void) { esb_w16(ESB_RELOAD_REG, ESB_UNLOCK1); esb_w16(ESB_RELOAD_REG, ESB_UNLOCK2); }

static int esb_probe(void)
{
    pci_err_t err;
    g.bdf = pci_device_find(0, ESB_VID, ESB_DID, PCI_CCODE_ANY);
    if (g.bdf == PCI_BDF_NONE) { logf_("esb: no 8086:25ab on the PCI bus"); return -1; }
    g.hdl = pci_device_attach(g.bdf, pci_attachFlags_OWNER, &err);
    if (g.hdl == NULL) { logf_("esb: pci_device_attach: %s", pci_strerror(err)); return -1; }

    pci_ba_t ba[7];
    int_t nba = (int_t)(sizeof ba / sizeof ba[0]);
    err = pci_device_read_ba(g.hdl, &nba, ba, pci_reqType_e_UNSPECIFIED);
    if (err != PCI_ERR_OK || nba < 1) { logf_("esb: read_ba: %s", pci_strerror(err)); return -1; }
    int bar = -1;
    for (int i = 0; i < nba; i++) if (ba[i].type == pci_asType_e_MEM) { bar = i; break; }
    if (bar < 0) { logf_("esb: no memory BAR"); return -1; }

    /* Make sure memory decoding is on (pci-server normally leaves it as BIOS set it). */
    pci_cmd_t cmd = 0;
    if (pci_device_read_cmd(g.bdf, &cmd) == PCI_ERR_OK && !(cmd & (1u << 1))) {
        err = pci_device_write_cmd(g.hdl, cmd | (1u << 1), &cmd);
        if (err != PCI_ERR_OK) logf_("esb: enabling MEM decode: %s", pci_strerror(err));
    }

    g.mmio = mmap_device_memory(NULL, (size_t)ba[bar].size, PROT_READ | PROT_WRITE | PROT_NOCACHE, 0, ba[bar].addr);
    if (g.mmio == MAP_FAILED) { logf_("esb: mmap_device_memory: %s", strerror(errno)); return -1; }

    uint8_t lock = 0;
    if ((err = pci_device_cfg_rd8(g.bdf, ESB_LOCK_REG, &lock)) != PCI_ERR_OK) {
        logf_("esb: read lock reg: %s", pci_strerror(err));
        return -1;
    }
    if (lock & ESB_WDT_LOCK) {
        /* Only possible if wdtd restarted within one boot: the dog is running and
         * locked. Never hand it to a new owner. */
        g.st.armed = 1;
        g.owner_ocb = NULL;
        g.locked_at_start = 1;
        logf_("esb: already ARMED+LOCKED at start (wdtd restarted?): refusing new owners; reset will follow");
    } else {
        /* Watchdog mode, reset output enabled, ~1 kHz, no interrupt; disabled for now. */
        cf8_port = mmap_device_io(4, 0xcf8);
        cfc_port = mmap_device_io(4, 0xcfc);
        if (cf8_port == MAP_DEVICE_FAILED || cfc_port == MAP_DEVICE_FAILED) {
            logf_("esb: mmap_device_io(0xcf8/0xcfc): %s", strerror(errno));
            return -1;
        }
        cfg_out16(ESB_CONFIG_REG, ESB_CONFIG_VAL);
        cfg_out8(ESB_LOCK_REG, 0x00);
        logf_("esb: config 0x60 <- 0x%04x (16-bit cycle), lock 0x68 <- 0x00 (8-bit cycle), lock now 0x%02x",
              ESB_CONFIG_VAL, cfg_in8(ESB_LOCK_REG));
    }

    /* Boot cause: the chip keeps a "previous timeout" flag across the reset it caused. */
    esb_unlock();
    uint16_t rl = esb_r16(ESB_RELOAD_REG);
    g.st.boot_cause = (rl & ESB_WDT_TIMEOUT) ? HW_BOOT_WATCHDOG : HW_BOOT_NORMAL;
    esb_unlock();
    esb_w16(ESB_RELOAD_REG, ESB_WDT_TIMEOUT | ESB_WDT_RELOAD);   /* clear flag */

    g.st.pci_bdf = (uint32_t)g.bdf;
    logf_("esb: found 8086:25ab at bdf 0x%x, BAR%d mem 0x%llx size %llu, boot cause %s",
          (unsigned)g.bdf, bar, (unsigned long long)ba[bar].addr, (unsigned long long)ba[bar].size,
          g.st.boot_cause == HW_BOOT_WATCHDOG ? "WATCHDOG" : "normal");
    return 0;
}

static uint32_t esb_set_timeout(uint32_t ms)
{
    /* Two stages, each `preload` counts: total ~= 2 * preload * 0.983 ms. */
    uint64_t preload = ((uint64_t)ms * 1000000ull) / (2 * ESB_NS_PER_COUNT);
    if (preload < 1) preload = 1;
    if (preload > 0xfffff) preload = 0xfffff;
    esb_unlock(); esb_w32(ESB_TIMER1_REG, (uint32_t)preload);
    esb_unlock(); esb_w32(ESB_TIMER2_REG, (uint32_t)preload);
    esb_unlock(); esb_w16(ESB_RELOAD_REG, ESB_WDT_RELOAD);
    return (uint32_t)((2 * preload * ESB_NS_PER_COUNT) / 1000000ull);
}

static int esb_start(void)
{
    esb_unlock(); esb_w16(ESB_RELOAD_REG, ESB_WDT_RELOAD);
    /* ENABLE + LOCK: once armed the dog cannot be stopped until reset. */
    cfg_out8(ESB_LOCK_REG, ESB_WDT_ENABLE | ESB_WDT_LOCK);
    uint8_t now = cfg_in8(ESB_LOCK_REG);
    logf_("esb: lock 0x68 <- 0x%02x (8-bit cycle), register now 0x%02x", ESB_WDT_ENABLE | ESB_WDT_LOCK, now);
    if ((now & (ESB_WDT_ENABLE | ESB_WDT_LOCK)) != (ESB_WDT_ENABLE | ESB_WDT_LOCK)) return -1;
    return 0;
}

static void esb_kick(void) { esb_unlock(); esb_w16(ESB_RELOAD_REG, ESB_WDT_RELOAD); }

/* ---------------- ib700 ---------------- */
static int ib700_probe(void)
{
    g.io_start = mmap_device_io(1, IB700_START);
    g.io_stop = mmap_device_io(1, IB700_STOP);
    if (g.io_start == MAP_DEVICE_FAILED || g.io_stop == MAP_DEVICE_FAILED) {
        logf_("ib700: mmap_device_io: %s", strerror(errno));
        return -1;
    }
    out8(g.io_stop, 0);
    g.st.boot_cause = HW_BOOT_UNKNOWN;   /* the ib700 has no timeout flag */
    logf_("ib700: ports 0x%x/0x%x mapped (ISA: presence cannot be probed; no boot-cause flag on this part)", IB700_START, IB700_STOP);
    return 0;
}

static uint8_t ib700_code;
static uint32_t ib700_set_timeout(uint32_t ms)
{
    /* Table: code n -> (30 - 2n) s, n = 0..15. Round up to a whole 2 s step. */
    uint32_t s = (ms + 999) / 1000;
    if (s < 2) s = 2;
    if (s > 30) s = 30;
    if (s & 1) s++;
    ib700_code = (uint8_t)((30 - s) / 2);
    return s * 1000;
}
static int ib700_start(void) { out8(g.io_start, ib700_code); return 0; }
static void ib700_kick(void) { out8(g.io_start, ib700_code); }

/* ---------------- resource manager ---------------- */
static int io_devctl(resmgr_context_t *ctp, io_devctl_t *msg, iofunc_ocb_t *ocb)
{
    int status = iofunc_devctl_default(ctp, msg, ocb);
    if (status != _RESMGR_DEFAULT) return status;

    void *data = _DEVCTL_DATA(msg->i);
    int nbytes = 0;

    switch (msg->i.dcmd) {
    case DCMD_HW_WDT_START: {
        if (g.st.armed) return EBUSY;
        if (!(ocb->ioflag & _IO_FLAG_WR)) return EPERM;
        if ((size_t)ctp->info.msglen < sizeof(msg->i) + sizeof(uint32_t)) return EBADMSG;
        uint32_t ms = *(uint32_t *)data;
        if (ms < 500 || ms > 60000) return EINVAL;
        g.st.timeout_ms = (g.backend == HW_BACKEND_I6300ESB) ? esb_set_timeout(ms) : ib700_set_timeout(ms);
        if ((g.backend == HW_BACKEND_I6300ESB ? esb_start() : ib700_start()) != 0) {
            logf_("START failed: hardware did not report enabled+locked; NOT armed");
            return EIO;
        }
        g.st.armed = 1;
        g.owner_ocb = ocb;
        g.st.owner_pid = (uint32_t)ctp->info.pid;
        g.st.last_kick_ns = mono_ns();
        logf_("ARMED backend=%s timeout=%u ms owner pid %u (no way out until reset)",
              g.backend == HW_BACKEND_I6300ESB ? "i6300esb" : "ib700", g.st.timeout_ms, g.st.owner_pid);
        break;
    }
    case DCMD_HW_WDT_KICK:
        if (!g.st.armed || ocb != g.owner_ocb) { g.st.rejected++; return EPERM; }
        if (g.backend == HW_BACKEND_I6300ESB) esb_kick(); else ib700_kick();
        g.st.kicks++;
        g.st.last_kick_ns = mono_ns();
        break;
    case DCMD_HW_WDT_STATUS:
        g.st.now_ns = mono_ns();
        memcpy(data, &g.st, sizeof g.st);
        nbytes = sizeof g.st;
        break;
    default:
        return ENOSYS;
    }
    memset(&msg->o, 0, sizeof msg->o);
    msg->o.nbytes = (uint32_t)nbytes;
    return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o + (size_t)nbytes);
}

static int io_close_ocb(resmgr_context_t *ctp, void *reserved, iofunc_ocb_t *ocb)
{
    if (ocb == g.owner_ocb) {
        g.owner_ocb = NULL;
        g.st.owner_pid = 0;
        logf_("owner closed /dev/wdt0 while ARMED: nobody can kick now; hardware reset in <= %u ms", g.st.timeout_ms);
    }
    return iofunc_close_ocb_default(ctp, reserved, ocb);
}

int main(int argc, char **argv)
{
    const char *backend = "esb";
    int opt;
    while ((opt = getopt(argc, argv, "b:v")) != -1) {
        if (opt == 'b') backend = optarg;
        else if (opt == 'v') g.verbose = 1;
        else { fprintf(stderr, "usage: wdtd [-b esb|ib700] [-v]\n"); return 2; }
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    g.st.version = HW_PROTO_VERSION;

    if (ThreadCtl(_NTO_TCTL_IO, 0) == -1) { logf_("ThreadCtl(_NTO_TCTL_IO): %s", strerror(errno)); return 1; }
    if (strcmp(backend, "esb") == 0) {
        g.backend = HW_BACKEND_I6300ESB;
        if (esb_probe() != 0) return 1;
    } else if (strcmp(backend, "ib700") == 0) {
        g.backend = HW_BACKEND_IB700;
        if (ib700_probe() != 0) return 1;
    } else {
        fprintf(stderr, "unknown backend %s\n", backend);
        return 2;
    }
    g.st.backend = (uint32_t)g.backend;

    dispatch_t *dpp = dispatch_create();
    if (!dpp) { logf_("dispatch_create: %s", strerror(errno)); return 1; }
    resmgr_attr_t rattr = {.nparts_max = 1, .msg_max_size = 1024};
    static resmgr_connect_funcs_t cfuncs;
    static resmgr_io_funcs_t iofuncs;
    static iofunc_attr_t attr;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs, _RESMGR_IO_NFUNCS, &iofuncs);
    iofuncs.devctl = io_devctl;
    iofuncs.close_ocb = io_close_ocb;
    iofunc_attr_init(&attr, S_IFCHR | 0600, NULL, NULL);
    if (resmgr_attach(dpp, &rattr, HW_WDT_PATH, _FTYPE_ANY, 0, &cfuncs, &iofuncs, &attr) == -1) {
        logf_("resmgr_attach %s: %s", HW_WDT_PATH, strerror(errno));
        return 1;
    }
    /* Idle priority only: a resmgr thread handles each message at the client's
     * priority (priority inheritance through message passing). */
    struct sched_param sp = {.sched_priority = 63};
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    logf_("%s ready (disarmed until an owner sends START)", HW_WDT_PATH);

    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    for (;;) {
        if ((ctp = dispatch_block(ctp)) == NULL) { logf_("dispatch_block: %s", strerror(errno)); return 1; }
        dispatch_handler(ctp);
    }
}
