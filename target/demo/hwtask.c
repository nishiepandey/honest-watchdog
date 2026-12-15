/* hwtask — a supervised demo workload (a stand-in for a controller, sensor
 * fusion or telemetry task). SIMULATED work; real QNX IPC.
 *
 * Main loop at <hz>: does a bounded chunk of work, then reports PROGRESS
 * (an advancing counter) to honestwd. A separate heartbeat thread reports
 * ALIVE every 50 ms no matter what the main loop is doing — the classic
 * "I'm alive" signal that a naive watchdog trusts.
 *
 * Fault hooks (used by hwfault, real faults, not flags the supervisor reads):
 *   SIGUSR1 -> genuine ABBA deadlock between the main loop and a logger thread
 *              (heartbeat thread keeps running)
 *   SIGUSR2 -> genuine crash (NULL store, SIGSEGV)
 *   SIGRTMIN -> genuine infinite loop in the main loop at the task's own priority
 *   file /tmp/hw_crashloop_<name> present at start -> crash 150 ms after start
 *
 * Usage: hwtask -n name -z hz [-d deadline_ms]
 */
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>
#include <sched.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include "../../include/honestwd.h"
#include "../../include/hw_client.h"

static volatile sig_atomic_t want_hang, want_crash, want_spin;
static pthread_mutex_t A = PTHREAD_MUTEX_INITIALIZER, B = PTHREAD_MUTEX_INITIALIZER;
static int coid = -1;
static const char *name = "task";

static void on_sig(int s)
{
    if (s == SIGUSR1) want_hang = 1;
    else if (s == SIGUSR2) want_crash = 1;
    else if (s == SIGRTMIN) want_spin = 1;
}

static void *heartbeat(void *arg)
{
    (void)arg;
    uint32_t seq = 0;
    for (;;) {
        hw_client_alive(coid, ++seq);
        usleep(50000);
    }
    return NULL;
}

static void *logger(void *arg)
{
    (void)arg;
    for (;;) {
        if (want_hang) {               /* lock order B -> A */
            pthread_mutex_lock(&B);
            usleep(20000);
            pthread_mutex_lock(&A);    /* blocks forever once main holds A */
            pthread_mutex_unlock(&A);
            pthread_mutex_unlock(&B);
        }
        usleep(5000);
    }
    return NULL;
}

static void do_work(uint32_t n)
{
    /* A bounded, deterministic chunk of CPU work (~tens of microseconds). */
    volatile double x = n;
    for (int i = 0; i < 2000; i++) x = x * 1.0000001 + 0.5;
}

int main(int argc, char **argv)
{
    unsigned hz = 100, deadline = 300;
    int opt;
    while ((opt = getopt(argc, argv, "n:z:d:")) != -1) {
        if (opt == 'n') name = optarg;
        else if (opt == 'z') hz = (unsigned)atoi(optarg);
        else if (opt == 'd') deadline = (unsigned)atoi(optarg);
    }
    if (!hz) hz = 1;
    signal(SIGUSR1, on_sig);
    signal(SIGUSR2, on_sig);
    signal(SIGRTMIN, on_sig);
    setvbuf(stdout, NULL, _IOLBF, 0);

    coid = hw_client_register(name, deadline);
    if (coid < 0) { fprintf(stderr, "%s: register with %s: %s\n", name, HW_SERVICE_NAME, strerror(errno)); return 1; }

    char flag[64];
    snprintf(flag, sizeof flag, "/tmp/hw_crashloop_%s", name);
    int crashloop = access(flag, F_OK) == 0;

    /* Drop below the supervisor (posix_spawn children inherit its FIFO 50)
     * before creating threads, so all three threads run at 20. */
    struct sched_param sp = {.sched_priority = 20};
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    pthread_t hb, lg;
    pthread_create(&hb, NULL, heartbeat, NULL);
    pthread_create(&lg, NULL, logger, NULL);

    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    long period_ns = 1000000000L / (long)hz;
    uint32_t progress = 0;
    struct timespec start = next;
    for (;;) {
        next.tv_nsec += period_ns;
        while (next.tv_nsec >= 1000000000L) { next.tv_nsec -= 1000000000L; next.tv_sec++; }
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);

        if (crashloop) {
            long el = (next.tv_sec - start.tv_sec) * 1000L + (next.tv_nsec - start.tv_nsec) / 1000000L;
            if (el > 150) want_crash = 1;
        }
        if (want_crash) { volatile int *p = NULL; *p = 1; }   /* real SIGSEGV */
        if (want_spin) { for (volatile unsigned long x = 0;; x++) { } }   /* real infinite loop at FIFO 20 */
        if (want_hang) {                                       /* lock order A -> B */
            pthread_mutex_lock(&A);
            usleep(20000);
            pthread_mutex_lock(&B);    /* deadlocks with logger(); heartbeat keeps going */
            pthread_mutex_unlock(&B);
            pthread_mutex_unlock(&A);
        }
        do_work(progress);
        hw_client_progress(coid, ++progress);
    }
}
