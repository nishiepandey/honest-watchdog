/* wdtop — live view of the honest watchdog (ANSI), or JSON lines with -j.
 *   wdtop            refresh 5x/s until Ctrl-C
 *   wdtop -1         one frame       wdtop -j [-1]   JSON line(s)
 * If the supervisor is gone, wdtop says so and keeps polling the driver
 * directly — a starved or dead supervisor is shown as STALE, never as LIVE. */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <devctl.h>
#include "../../include/honestwd.h"
#include "../../core/hw_policy.h"

static const char *col(int s)
{
    switch (s) {
    case HW_T_HEALTHY: return "\033[1;32m";
    case HW_T_STARTING: case HW_T_RESTARTING: return "\033[1;33m";
    default: return "\033[1;31m";
    }
}

static void json_str(const char *s)
{
    putchar('"');
    for (; *s; s++) {
        if (*s == '"' || *s == '\\') { putchar('\\'); putchar(*s); }
        else if ((unsigned char)*s < 0x20) printf("\\u%04x", *s);
        else putchar(*s);
    }
    putchar('"');
}

static int get_status(int *coid, hw_status_reply_t *r)
{
    if (*coid < 0) *coid = name_open(HW_SERVICE_NAME, 0);
    if (*coid < 0) return -1;
    hw_status_msg_t q = {.type = HW_MSG_STATUS, .version = HW_PROTO_VERSION};
    /* Bounded wait: a starved supervisor must not freeze the viewer. */
    uint64_t to = 300000000ull;
    TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, NULL, &to, NULL);
    if (MsgSend(*coid, &q, sizeof q, r, sizeof *r) == -1) { name_close(*coid); *coid = -1; return -1; }
    return 0;
}

int main(int argc, char **argv)
{
    int json = 0, once = 0, opt;
    while ((opt = getopt(argc, argv, "j1")) != -1) { if (opt == 'j') json = 1; else if (opt == '1') once = 1; }
    int coid = -1;
    static hw_status_reply_t r;
    for (;;) {
        struct timespec now; clock_gettime(CLOCK_MONOTONIC, &now);
        double t = now.tv_sec + now.tv_nsec / 1e9;
        int ok = get_status(&coid, &r) == 0;
        hw_wdt_status_t w = {0};
        if (!ok) {
            int fd = open(HW_WDT_PATH, O_RDONLY);
            if (fd >= 0) { devctl(fd, DCMD_HW_WDT_STATUS, &w, sizeof w, NULL); close(fd); }
        } else {
            w = r.wdt;
        }
        double since_kick = w.last_kick_ns ? (w.now_ns - w.last_kick_ns) / 1e6 : -1;
        if (json) {
            printf("{\"t\":%.3f,\"supervisor\":%s,\"mode\":\"%s\",\"escalated\":%u,\"kicks\":%llu,\"withheld\":%llu,"
                   "\"hw_armed\":%u,\"hw_backend\":\"%s\",\"hw_timeout_ms\":%u,\"ms_since_kick\":%.1f,\"boot_cause\":%u,\"prev_reset\":",
                   t, ok ? "\"LIVE\"" : "\"STALE\"", ok ? (r.mode ? "naive" : "honest") : "?", ok ? r.escalated : 0,
                   (unsigned long long)(ok ? r.kicks_sent : 0), (unsigned long long)(ok ? r.kicks_withheld : 0),
                   w.armed, w.backend == HW_BACKEND_I6300ESB ? "i6300esb" : w.backend == HW_BACKEND_IB700 ? "ib700" : "none",
                   w.timeout_ms, since_kick, w.boot_cause);
            json_str(ok ? r.prev_reset : "");
            printf(",\"reason\":");
            json_str(ok ? r.escalation_reason : "");
            printf(",\"tasks\":[");
            for (uint32_t i = 0; ok && i < r.ntasks && i < HW_MAX_TASKS; i++)
                printf("%s{\"name\":\"%s\",\"state\":\"%s\",\"pid\":%u,\"progress\":%u,\"alive\":%u,\"age_ms\":%u,\"deadline_ms\":%u,\"restarts\":%u}",
                       i ? "," : "", r.task[i].name, hw_state_name((int)r.task[i].state), r.task[i].pid,
                       r.task[i].progress, r.task[i].alive_seq, r.task[i].progress_age_ms, r.task[i].deadline_ms, r.task[i].restarts);
            printf("]}\n");
        } else {
            printf("\033[H\033[2J");
            printf("\033[1mHONEST WATCHDOG\033[0m  QNX 8.0  /dev/wdt0  t=%.1fs\n", t);
            if (!ok) {
                printf("\n  supervisor: \033[1;31mSTALE — no reply within 300 ms (starved or dead)\033[0m\n");
            } else {
                printf("  mode: %s   prev reset: %s\n", r.mode ? "\033[1;31mNAIVE (timer kicks)\033[0m" : "\033[1;32mHONEST (progress kicks)\033[0m", r.prev_reset);
                printf("\n  %-8s %-11s %6s %10s %8s %9s %8s\n", "TASK", "STATE", "PID", "PROGRESS", "ALIVE", "AGE ms", "RESTART");
                for (uint32_t i = 0; i < r.ntasks && i < HW_MAX_TASKS; i++)
                    printf("  %-8s %s%-11s\033[0m %6u %10u %8u %5u/%-4u %6u\n", r.task[i].name, col((int)r.task[i].state),
                           hw_state_name((int)r.task[i].state), r.task[i].pid, r.task[i].progress, r.task[i].alive_seq,
                           r.task[i].progress_age_ms, r.task[i].deadline_ms, r.task[i].restarts);
                printf("\n  kicks sent %llu   withheld %llu   %s\n", (unsigned long long)r.kicks_sent,
                       (unsigned long long)r.kicks_withheld, r.escalated ? "\033[1;31mESCALATED\033[0m" : "");
                if (r.escalated) printf("  reason: %s\n", r.escalation_reason);
            }
            printf("\n  hardware: %s  %s  timeout %u ms  last kick %.0f ms ago%s\n",
                   w.backend == HW_BACKEND_I6300ESB ? "Intel 6300ESB" : w.backend == HW_BACKEND_IB700 ? "IB700" : "?",
                   w.armed ? "ARMED" : "disarmed", w.timeout_ms, since_kick,
                   (w.armed && since_kick > w.timeout_ms / 2) ? "  \033[1;31m<- reset approaching\033[0m" : "");
        }
        fflush(stdout);
        if (once) return ok ? 0 : 3;
        usleep(200000);
    }
}
