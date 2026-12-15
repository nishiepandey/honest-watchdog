/* honestwd — the honest watchdog supervisor (QNX 8.0).
 *
 * Owns /dev/wdt0 and kicks the hardware only while every supervised task
 * proves *progress* (an advancing counter) within its deadline. Liveness
 * heartbeats are recorded but never count. Escalation ladder:
 *   1. a task stalls or dies           -> kill + respawn it (bounded grace)
 *   2. it keeps failing (crash-loop)    -> write last words, withhold kicks
 *   3. nothing can run (runaway / supervisor death) -> kicks stop by themselves
 *   => the hardware watchdog resets the machine; on the next boot the driver's
 *      boot-cause flag plus the last words say why.
 * -m naive reproduces the common anti-pattern (kick on a timer regardless).
 *
 * Usage: honestwd [-m honest|naive] [-T hw_timeout_ms] [-p period_ms] [-r max_restarts]
 *                 [-j journal_dir] [-x task_binary] name:deadline_ms:hz ...
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>
#include <sched.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <devctl.h>
#include "../../include/honestwd.h"
#include "../../core/hw_policy.h"

extern char **environ;

typedef struct {
    char name[HW_NAME_MAX];
    uint32_t deadline_ms, hz;
    pid_t pid;
    int scoid;
} task_rt_t;

static hw_policy_t P;
static task_rt_t T[HW_MAX_TASKS];
static int wdt_fd = -1;
static const char *task_bin = "/tmp/hw/hwtask";
static const char *journal_dir = "/data/honestwd";
static uint32_t hw_timeout_ms = 3000, period_ms = 100;
static uint64_t t0_ns;
static char prev_reset[96] = "unknown";
static hw_wdt_status_t wdt_st;

static uint64_t mono_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static void ev(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    printf("[honestwd %10.3f] ", mono_ns() / 1e9);
    vprintf(fmt, ap);
    putchar('\n');
    fflush(stdout);
    va_end(ap);
}

static pid_t spawn_task(int i)
{
    char hz[16], dl[16];
    snprintf(hz, sizeof hz, "%u", T[i].hz);
    snprintf(dl, sizeof dl, "%u", T[i].deadline_ms);
    char *argv[] = {(char *)task_bin, "-n", T[i].name, "-z", hz, "-d", dl, NULL};
    pid_t pid;
    int rc = posix_spawn(&pid, task_bin, NULL, NULL, argv, environ);
    if (rc != 0) { ev("SPAWN %s failed: %s", T[i].name, strerror(rc)); return -1; }
    T[i].pid = pid;
    T[i].scoid = -1;
    return pid;
}

static int task_by_scoid(int scoid)
{
    for (size_t i = 0; i < P.ntasks; i++) if (T[i].scoid == scoid) return (int)i;
    return -1;
}

static void journal_last_words(const char *why)
{
    char path[256];
    mkdir(journal_dir, 0755);
    snprintf(path, sizeof path, "%s/lastwords", journal_dir);
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) { ev("JOURNAL open %s: %s", path, strerror(errno)); return; }
    char buf[160];
    int n = snprintf(buf, sizeof buf, "%s\n", why);
    if (write(fd, buf, (size_t)n) != n) ev("JOURNAL write: %s", strerror(errno));
    fsync(fd);
    close(fd);
}

static void read_boot_cause(void)
{
    char path[256], words[96] = "";
    snprintf(path, sizeof path, "%s/lastwords", journal_dir);
    FILE *f = fopen(path, "r");
    if (f) {
        if (fgets(words, sizeof words, f)) words[strcspn(words, "\n")] = 0;
        fclose(f);
        unlink(path);
    }
    if (wdt_st.boot_cause == HW_BOOT_WATCHDOG)
        snprintf(prev_reset, sizeof prev_reset, "WATCHDOG: %s",
                 words[0] ? words : "no last words (supervisor could not run)");
    else if (wdt_st.boot_cause == HW_BOOT_NORMAL)
        snprintf(prev_reset, sizeof prev_reset, "normal power-on%s%s", words[0] ? "; stale note: " : "", words);
    else
        snprintf(prev_reset, sizeof prev_reset, "unknown (no chip flag)%s%s", words[0] ? "; last words: " : "", words);
}

static void fill_status(hw_status_reply_t *r)
{
    memset(r, 0, sizeof *r);
    r->version = HW_PROTO_VERSION;
    r->mode = (uint32_t)P.mode;
    r->escalated = (uint32_t)P.escalated;
    r->ntasks = (uint32_t)P.ntasks;
    r->kicks_sent = P.kicks_sent;
    r->kicks_withheld = P.kicks_withheld;
    uint64_t now = mono_ns();
    r->uptime_ms = (now - t0_ns) / 1000000ull;
    snprintf(r->escalation_reason, sizeof r->escalation_reason, "%s", P.reason);
    snprintf(r->prev_reset, sizeof r->prev_reset, "%s", prev_reset);
    if (wdt_fd >= 0) devctl(wdt_fd, DCMD_HW_WDT_STATUS, &r->wdt, sizeof r->wdt, NULL);
    for (size_t i = 0; i < P.ntasks; i++) {
        hw_task_t *t = &P.task[i];
        hw_task_status_t *o = &r->task[i];
        snprintf(o->name, sizeof o->name, "%s", t->name);
        o->state = (uint32_t)t->state;
        o->pid = T[i].pid > 0 ? (uint32_t)T[i].pid : 0;
        o->deadline_ms = t->deadline_ms;
        o->restarts = t->restarts;
        o->progress = t->progress;
        o->alive_seq = t->alive_seq;
        o->progress_age_ms = t->have_progress ? (uint32_t)((now - t->last_progress_ns) / 1000000ull) : 0;
    }
}

static void do_restart(int i, const char *why)
{
    uint64_t now = mono_ns();
    ev("DETECT %s: %s (progress age %llu ms, deadline %u ms)", T[i].name, why,
       P.task[i].have_progress ? (unsigned long long)((now - P.task[i].last_progress_ns) / 1000000ull) : 0ull,
       P.task[i].deadline_ms);
    if (T[i].pid > 0) {
        kill(T[i].pid, SIGKILL);
        waitpid(T[i].pid, NULL, 0);      /* SIGKILL is immediate; reap before respawn */
    }
    T[i].scoid = -1;   /* the old connection's DISCONNECT pulse is detached when it arrives */
    hw_policy_restarted(&P, i, mono_ns());
    pid_t pid = spawn_task(i);
    ev("RESTART %s -> pid %d (restart #%u)", T[i].name, (int)pid, P.task[i].restarts);
}

static void reap_children(void)
{
    int status;
    pid_t pid;
    while ((pid = waitpid(-1, &status, WNOHANG)) > 0) {
        for (size_t i = 0; i < P.ntasks; i++) {
            if (T[i].pid == pid) {
                ev("EXIT %s pid %d %s %d", T[i].name, (int)pid,
                   WIFSIGNALED(status) ? "signal" : "status",
                   WIFSIGNALED(status) ? WTERMSIG(status) : WEXITSTATUS(status));
                T[i].pid = -1;
                hw_policy_dead(&P, (int)i, mono_ns());
            }
        }
    }
}

int main(int argc, char **argv)
{
    int mode = HW_MODE_HONEST, opt;
    uint32_t max_restarts = 3, window_ms = HW_RESTART_WINDOW_MS;
    while ((opt = getopt(argc, argv, "m:T:p:r:w:j:x:")) != -1) {
        switch (opt) {
        case 'm': mode = strcmp(optarg, "naive") == 0 ? HW_MODE_NAIVE : HW_MODE_HONEST; break;
        case 'T': hw_timeout_ms = (uint32_t)atoi(optarg); break;
        case 'p': period_ms = (uint32_t)atoi(optarg); break;
        case 'r': max_restarts = (uint32_t)atoi(optarg); break;
        case 'w': window_ms = (uint32_t)atoi(optarg); break;
        case 'j': journal_dir = optarg; break;
        case 'x': task_bin = optarg; break;
        default:
            fprintf(stderr, "usage: honestwd [-m honest|naive] [-T ms] [-p ms] [-r n] [-w window_ms] [-j dir] [-x bin] name:deadline_ms:hz ...\n");
            return 2;
        }
    }
    if (period_ms < 10 || period_ms > 999 || period_ms * 3 > hw_timeout_ms) {
        fprintf(stderr, "period must be 10..999 ms and at most a third of the hardware timeout\n");
        return 2;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    t0_ns = mono_ns();
    hw_policy_init(&P, mode, max_restarts);
    if (window_ms >= 1000) P.window_ms = window_ms;

    /* Supervisor priority: above every supervised task, below the driver. */
    struct sched_param sp = {.sched_priority = 50};
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);

    name_attach_t *att = name_attach(NULL, HW_SERVICE_NAME, 0);
    if (!att) { ev("name_attach: %s", strerror(errno)); return 1; }
    int self_coid = ConnectAttach(0, 0, att->chid, _NTO_SIDE_CHANNEL, 0);
    if (self_coid == -1) { ev("ConnectAttach: %s", strerror(errno)); return 1; }

    /* O_CLOEXEC: spawned tasks must not inherit (and share) the owner's open of /dev/wdt0. */
    wdt_fd = open(HW_WDT_PATH, O_RDWR | O_CLOEXEC);
    if (wdt_fd < 0) { ev("open %s: %s (is wdtd running?)", HW_WDT_PATH, strerror(errno)); return 1; }
    devctl(wdt_fd, DCMD_HW_WDT_STATUS, &wdt_st, sizeof wdt_st, NULL);
    read_boot_cause();
    ev("BOOT previous reset: %s", prev_reset);

    for (int a = optind; a < argc; a++) {
        char name[HW_NAME_MAX];
        unsigned dl = 0, hz = 0;
        if (sscanf(argv[a], "%15[^:]:%u:%u", name, &dl, &hz) != 3 || !dl || !hz) {
            ev("bad task spec %s (want name:deadline_ms:hz)", argv[a]);
            return 2;
        }
        int i = hw_policy_add(&P, name, dl, 2000, mono_ns());
        if (i < 0) { ev("too many tasks"); return 2; }
        snprintf(T[i].name, sizeof T[i].name, "%s", name);
        T[i].deadline_ms = dl;
        T[i].hz = hz;
        T[i].scoid = -1;
    }

    uint32_t timeout = hw_timeout_ms;
    int rc = devctl(wdt_fd, DCMD_HW_WDT_START, &timeout, sizeof timeout, NULL);
    if (rc != EOK) {   /* devctl returns the error; it does not set errno */
        ev("WDT START failed: %s", strerror(rc));
        return 1;
    }
    devctl(wdt_fd, DCMD_HW_WDT_STATUS, &wdt_st, sizeof wdt_st, NULL);
    ev("ARMED hardware watchdog: %s, timeout %u ms, mode %s, period %u ms, max %u restarts",
       wdt_st.backend == HW_BACKEND_I6300ESB ? "Intel 6300ESB (PCI)" : "IB700 (ISA)",
       wdt_st.timeout_ms, mode == HW_MODE_NAIVE ? "NAIVE (kicks on a timer)" : "HONEST (kicks only on progress)",
       period_ms, P.max_restarts);
    ev("POLICY crash-loop = %u restarts within %u ms, then escalate", P.max_restarts, P.window_ms);

    for (size_t i = 0; i < P.ntasks; i++) {
        pid_t pid = spawn_task((int)i);
        hw_policy_registered(&P, (int)i, mono_ns());   /* starts its grace window */
        P.task[i].state = HW_T_STARTING;
        ev("SPAWN %s pid %d deadline %u ms rate %u Hz", T[i].name, (int)pid, T[i].deadline_ms, T[i].hz);
    }

    struct sigevent sev;
    /* Explicit priority: PRIO_INHERIT would mean the process's *initial* priority. */
    SIGEV_PULSE_INIT(&sev, self_coid, 50, HW_PULSE_TICK, 0);
    timer_t tid;
    if (timer_create(CLOCK_MONOTONIC, &sev, &tid) == -1) { ev("timer_create: %s", strerror(errno)); return 1; }
    struct itimerspec its = {.it_value = {0, (long)period_ms * 1000000L}, .it_interval = {0, (long)period_ms * 1000000L}};
    if (timer_settime(tid, 0, &its, NULL) == -1) { ev("timer_settime: %s", strerror(errno)); return 1; }

    int last_kick = 1;
    union {
        struct _pulse pulse;
        uint16_t type;
        hw_register_msg_t reg;
        hw_status_msg_t st;
        hw_mark_msg_t mark;
        char raw[512];
    } msg;

    for (;;) {
        struct _msg_info info;
        rcvid_t rcvid = MsgReceive(att->chid, &msg, sizeof msg, &info);
        if (rcvid == -1) { if (errno == EINTR) continue; ev("MsgReceive: %s", strerror(errno)); return 1; }

        if (rcvid == 0) {     /* pulse */
            int code = msg.pulse.code;
            if (code == HW_PULSE_TICK) {
                reap_children();
                hw_action_t act[HW_MAX_TASKS];
                int kick = 0;
                int n = hw_policy_tick(&P, mono_ns(), &kick, act, HW_MAX_TASKS);
                for (int k = 0; k < n; k++) {
                    if (act[k].kind == HW_ACT_RESTART) {
                        do_restart(act[k].task, act[k].why);
                    } else if (act[k].kind == HW_ACT_ESCALATE) {
                        ev("ESCALATE %s", act[k].why);
                        journal_last_words(act[k].why);
                        ev("WITHHOLD kicks permanently; hardware reset in <= %u ms", wdt_st.timeout_ms);
                    }
                }
                if (kick && wdt_fd >= 0) {
                    int krc = devctl(wdt_fd, DCMD_HW_WDT_KICK, NULL, 0, NULL);
                    if (krc != EOK) ev("KICK refused: %s", strerror(krc));
                } else if (last_kick) {
                    ev("NO-KICK: not every task proved progress");
                }
                if (kick && !last_kick) ev("KICK resumed");
                last_kick = kick;
            } else if (code == HW_PULSE_PROGRESS || code == HW_PULSE_ALIVE) {
                int i = task_by_scoid(msg.pulse.scoid);
                if (i >= 0) {
                    if (code == HW_PULSE_PROGRESS) {
                        int was = P.task[i].state;
                        if (hw_policy_progress(&P, i, (uint32_t)msg.pulse.value.sival_int, mono_ns()) &&
                            was != HW_T_HEALTHY)
                            ev("HEALTHY %s (progress %d)", T[i].name, msg.pulse.value.sival_int);
                    } else {
                        hw_policy_alive(&P, i, (uint32_t)msg.pulse.value.sival_int);
                    }
                }
            } else if (code == _PULSE_CODE_COIDDEATH) {
                ev("WDT driver connection lost (coid %d): kicks impossible, hardware reset imminent",
                   msg.pulse.value.sival_int);
                ConnectDetach(msg.pulse.value.sival_int);
                wdt_fd = -1;
            } else if (code == _PULSE_CODE_DISCONNECT) {
                int scoid = msg.pulse.scoid;
                int i = task_by_scoid(scoid);
                if (i >= 0) {
                    ev("DISCONNECT %s (process gone)", T[i].name);
                    T[i].scoid = -1;
                    hw_policy_dead(&P, i, mono_ns());
                }
                ConnectDetach(scoid);
            }
            continue;
        }

        /* messages */
        if (msg.type == _IO_CONNECT) { MsgReply(rcvid, EOK, NULL, 0); continue; }
        if (msg.type > _IO_BASE && msg.type <= _IO_MAX) { MsgError(rcvid, ENOSYS); continue; }
        switch (msg.type) {
        case HW_MSG_REGISTER: {
            if ((size_t)info.msglen < sizeof msg.reg) { MsgError(rcvid, EBADMSG); break; }
            msg.reg.name[HW_NAME_MAX - 1] = 0;
            int i = hw_policy_find(&P, msg.reg.name);
            /* Only the process this supervisor spawned may speak for a task. */
            if (i < 0 || T[i].pid != info.pid) {
                ev("REJECT register '%s' from pid %d (not the supervised process)", msg.reg.name, (int)info.pid);
                MsgError(rcvid, EPERM);
                break;
            }
            T[i].scoid = info.scoid;
            hw_policy_registered(&P, i, mono_ns());
            ev("REGISTER %s pid %d", T[i].name, (int)info.pid);
            MsgReply(rcvid, EOK, &i, sizeof i);
            break;
        }
        case HW_MSG_STATUS: {
            static hw_status_reply_t r;
            fill_status(&r);
            MsgReply(rcvid, EOK, &r, sizeof r);
            break;
        }
        case HW_MSG_MARK:
            if ((size_t)info.msglen < sizeof msg.mark) { MsgError(rcvid, EBADMSG); break; }
            msg.mark.text[sizeof msg.mark.text - 1] = 0;
            ev("MARK %s (from pid %d)", msg.mark.text, (int)info.pid);
            MsgReply(rcvid, EOK, NULL, 0);
            break;
        default:
            MsgError(rcvid, ENOSYS);
        }
    }
}
