/* hwfault — inject one real fault and stamp it into the supervisor log
 * (HW_MSG_MARK) on the same target clock first.
 *   hwfault hang <task>       ABBA deadlock in the task's main loop (heartbeat stays alive)
 *   hwfault crash <task>      SIGSEGV in the task
 *   hwfault spin <task>       infinite loop in the task's main loop (at the task's priority)
 *   hwfault crashloop <task>  task crashes again on every restart
 *   hwfault clear             remove crash-loop flags
 *   hwfault runaway           highest allowed FIFO (<=253) busy loop (starves the single vCPU)
 *   hwfault killsup           SIGKILL the supervisor itself
 */
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include "../../include/honestwd.h"

static int coid = -1;

static void mark(const char *what, const char *task)
{
    hw_mark_msg_t m = {.type = HW_MSG_MARK, .version = HW_PROTO_VERSION};
    snprintf(m.text, sizeof m.text, "FAULT %s %s", what, task ? task : "");
    if (MsgSend(coid, &m, sizeof m, NULL, 0) == -1) fprintf(stderr, "mark: %s\n", strerror(errno));
}

static pid_t task_pid(const char *task)
{
    static hw_status_reply_t r;
    hw_status_msg_t q = {.type = HW_MSG_STATUS, .version = HW_PROTO_VERSION};
    if (MsgSend(coid, &q, sizeof q, &r, sizeof r) == -1) return -1;
    for (uint32_t i = 0; i < r.ntasks && i < HW_MAX_TASKS; i++)
        if (strncmp(r.task[i].name, task, HW_NAME_MAX) == 0) return (pid_t)r.task[i].pid;
    return -1;
}

int main(int argc, char **argv)
{
    if (argc < 2) { fprintf(stderr, "usage: hwfault hang|crash|spin|crashloop <task> | clear | runaway | killsup\n"); return 2; }
    const char *what = argv[1], *task = argc > 2 ? argv[2] : NULL;
    coid = name_open(HW_SERVICE_NAME, 0);
    if (coid < 0) { fprintf(stderr, "name_open(%s): %s\n", HW_SERVICE_NAME, strerror(errno)); return 1; }

    if (!strcmp(what, "clear")) {
        system("rm -f /tmp/hw_crashloop_*");
        puts("crash-loop flags cleared");
        return 0;
    }
    if (!strcmp(what, "runaway")) {
        mark("runaway", "fifo-max");
        /* QNX 8 reserves 255 (IPI) and 254 (clock IST): take the highest priority
         * an ordinary FIFO thread may have, and report what we actually got. */
        int got = -1;
        for (int prio = 253; prio > 60 && got < 0; prio--) {
            struct sched_param sp = {.sched_priority = prio};
            if (pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp) == EOK) {
                int pol; struct sched_param rb;
                if (pthread_getschedparam(pthread_self(), &pol, &rb) == EOK && pol == SCHED_FIFO) got = rb.sched_priority;
            }
        }
        if (got < 0) { fprintf(stderr, "runaway: could not raise priority above 60\n"); return 1; }
        fprintf(stderr, "runaway: spinning at SCHED_FIFO %d forever (single vCPU)\n", got);
        char what_prio[24];
        snprintf(what_prio, sizeof what_prio, "now-at-FIFO-%d", got);
        mark("runaway", what_prio);   /* delivered at our priority, so it is logged before we spin */
        for (volatile unsigned long x = 0;; x++) { }
    }
    if (!strcmp(what, "killsup")) {
        struct _server_info si;
        if (ConnectServerInfo(0, coid, &si) == -1) { perror("ConnectServerInfo"); return 1; }
        mark("killsup", "honestwd");
        printf("killing supervisor pid %d\n", (int)si.pid);
        return kill(si.pid, SIGKILL) == 0 ? 0 : 1;
    }
    if (!task) { fprintf(stderr, "%s needs a task name\n", what); return 2; }
    pid_t pid = task_pid(task);
    if (pid <= 0) { fprintf(stderr, "no running task '%s'\n", task); return 1; }
    if (!strcmp(what, "crashloop")) {
        char flag[64];
        snprintf(flag, sizeof flag, "/tmp/hw_crashloop_%s", task);
        int fd = open(flag, O_CREAT | O_WRONLY, 0644);
        if (fd >= 0) close(fd);
        what = "crash";
        mark("crashloop", task);
    } else {
        mark(what, task);
    }
    int sig = !strcmp(what, "hang") ? SIGUSR1 : !strcmp(what, "crash") ? SIGUSR2 : !strcmp(what, "spin") ? SIGRTMIN : 0;
    if (!sig) { fprintf(stderr, "unknown fault %s\n", what); return 2; }
    if (kill(pid, sig) != 0) { perror("kill"); return 1; }
    printf("injected %s into %s (pid %d)\n", argv[1], task, (int)pid);
    return 0;
}
