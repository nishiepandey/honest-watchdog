/* Honest Watchdog — shared wire contract between /dev/wdt0 (wdtd), the
 * supervisor (honestwd), supervised tasks and the wdtop viewer.
 * Pure C11; the QNX-only parts are guarded by __QNXNTO__. */
#ifndef HONESTWD_H
#define HONESTWD_H
#include <stdint.h>

#define HW_PROTO_VERSION 1u
#define HW_NAME_MAX 16
#define HW_MAX_TASKS 8
#define HW_SERVICE_NAME "honestwd"
#define HW_WDT_PATH "/dev/wdt0"

/* ---- /dev/wdt0 devctl interface -------------------------------------- */
enum hw_backend { HW_BACKEND_NONE = 0, HW_BACKEND_I6300ESB = 1, HW_BACKEND_IB700 = 2 };
enum hw_boot_cause { HW_BOOT_UNKNOWN = 0, HW_BOOT_NORMAL = 1, HW_BOOT_WATCHDOG = 2 };

typedef struct {
    uint32_t version;
    uint32_t backend;        /* enum hw_backend */
    uint32_t armed;          /* 1 once started; there is no way to disarm from the owner's death */
    uint32_t timeout_ms;     /* effective hardware timeout (both stages) */
    uint32_t boot_cause;     /* enum hw_boot_cause, read from the chip at driver start */
    uint32_t owner_pid;      /* pid that armed it; 0 if the owner closed or died */
    uint64_t kicks;          /* accepted kicks since arm */
    uint64_t rejected;       /* kicks refused (not the owner, or not armed) */
    uint64_t last_kick_ns;   /* CLOCK_MONOTONIC of last accepted kick, 0 = never */
    uint64_t now_ns;         /* CLOCK_MONOTONIC when this status was taken */
    uint32_t pci_bdf;        /* i6300ESB location (bus<<8|dev<<3|fn), 0 for ib700 */
    uint32_t reserved;
} hw_wdt_status_t;

#ifdef __QNXNTO__
#include <devctl.h>
#define DCMD_HW_WDT_START   __DIOT(_DCMD_MISC, 0x0a1, uint32_t)   /* timeout_ms in */
#define DCMD_HW_WDT_KICK    __DION(_DCMD_MISC, 0x0a2)
#define DCMD_HW_WDT_STATUS  __DIOF(_DCMD_MISC, 0x0a3, hw_wdt_status_t)
#endif

/* ---- honestwd service messages ---------------------------------------- */
/* Pulse codes from tasks (MsgSendPulse on the name_open() connection).      */
#define HW_PULSE_PROGRESS  (_PULSE_CODE_MINAVAIL + 1)  /* value = progress counter (must advance) */
#define HW_PULSE_ALIVE     (_PULSE_CODE_MINAVAIL + 2)  /* value = heartbeat seq (liveness only)   */
#define HW_PULSE_TICK      (_PULSE_CODE_MINAVAIL + 3)  /* supervisor's own timer                  */

enum hw_msg_type { HW_MSG_REGISTER = 0x4877 /* 'Hw' */, HW_MSG_STATUS, HW_MSG_MARK };

typedef struct {
    uint16_t type;           /* _IO_MAX+1.. range keeps clear of _IO_CONNECT etc. */
    uint16_t version;
    uint32_t pid;
    uint32_t deadline_ms;    /* max allowed time between two advancing progress reports */
    char name[HW_NAME_MAX];
} hw_register_msg_t;

typedef struct {
    uint16_t type;
    uint16_t version;
    uint32_t reserved;
} hw_status_msg_t;

/* HW_MSG_MARK: a fault injector stamps an event into the supervisor log on
 * the same target clock (used for detection-latency measurement). */
typedef struct {
    uint16_t type;
    uint16_t version;
    uint32_t reserved;
    char text[48];
} hw_mark_msg_t;

enum hw_task_state {
    HW_T_EMPTY = 0, HW_T_STARTING, HW_T_HEALTHY, HW_T_STALLED, HW_T_DEAD, HW_T_RESTARTING, HW_T_FAILED
};
enum hw_mode { HW_MODE_HONEST = 0, HW_MODE_NAIVE = 1 };

typedef struct {
    char name[HW_NAME_MAX];
    uint32_t state;          /* enum hw_task_state */
    uint32_t pid;
    uint32_t deadline_ms;
    uint32_t restarts;
    uint32_t progress;       /* last accepted progress counter */
    uint32_t alive_seq;      /* last heartbeat seq (shown, never trusted) */
    uint32_t progress_age_ms;/* since last advancing progress */
    uint32_t reserved;
} hw_task_status_t;

typedef struct {
    uint32_t version;
    uint32_t mode;           /* enum hw_mode */
    uint32_t escalated;      /* 1 = kicks permanently withheld this boot */
    uint32_t ntasks;
    uint64_t kicks_sent;
    uint64_t kicks_withheld;
    uint64_t uptime_ms;
    char escalation_reason[64];
    char prev_reset[96];     /* boot cause + recorded last words, if any */
    hw_wdt_status_t wdt;
    hw_task_status_t task[HW_MAX_TASKS];
} hw_status_reply_t;

#endif
