/* Honest Watchdog decision core: pure, clock-injected, no OS calls.
 * Compiled unchanged into the QNX supervisor and the host unit tests. */
#ifndef HW_POLICY_H
#define HW_POLICY_H
#include <stdint.h>
#include <stddef.h>
#include "../include/honestwd.h"

#define HW_RESTART_WINDOW_MS 60000u  /* default crash-loop window */
#define HW_RESTART_RING 8            /* max_restarts is clamped to this */

typedef struct {
    char name[HW_NAME_MAX];
    int state;                  /* enum hw_task_state */
    uint32_t deadline_ms;
    uint32_t grace_ms;          /* time a (re)started task has to register + make progress */
    int have_progress;
    uint32_t progress;          /* last accepted counter */
    uint32_t alive_seq;
    uint64_t last_progress_ns;  /* last *advancing* progress */
    uint64_t state_since_ns;
    uint32_t restarts;          /* total this boot */
    uint64_t restart_ns[HW_RESTART_RING]; /* ring of recent restart times */
    uint32_t restart_idx;
} hw_task_t;

typedef struct {
    int mode;                   /* enum hw_mode */
    uint32_t max_restarts;      /* in window_ms before escalating */
    uint32_t window_ms;         /* crash-loop window (default HW_RESTART_WINDOW_MS) */
    int escalated;
    char reason[64];
    uint64_t kicks_sent, kicks_withheld;
    size_t ntasks;
    hw_task_t task[HW_MAX_TASKS];
} hw_policy_t;

enum hw_action_kind { HW_ACT_NONE = 0, HW_ACT_RESTART, HW_ACT_ESCALATE };
typedef struct { int kind; int task; char why[64]; } hw_action_t;

void hw_policy_init(hw_policy_t *p, int mode, uint32_t max_restarts);
int  hw_policy_add(hw_policy_t *p, const char *name, uint32_t deadline_ms, uint32_t grace_ms, uint64_t now_ns);
int  hw_policy_find(const hw_policy_t *p, const char *name);
/* Task (re)registered after spawn. */
void hw_policy_registered(hw_policy_t *p, int t, uint64_t now_ns);
/* Progress report; accepted only if the counter advances. Returns 1 if accepted. */
int  hw_policy_progress(hw_policy_t *p, int t, uint32_t counter, uint64_t now_ns);
/* Liveness heartbeat: recorded for display, never counts as health. */
void hw_policy_alive(hw_policy_t *p, int t, uint32_t seq);
/* Connection to the task vanished (process died). */
void hw_policy_dead(hw_policy_t *p, int t, uint64_t now_ns);
/* Supervisor carried out a restart for task t. */
void hw_policy_restarted(hw_policy_t *p, int t, uint64_t now_ns);
/* Periodic evaluation. Fills at most max actions; returns how many.
 * *kick is set to 1 if the hardware may be kicked this period. */
int  hw_policy_tick(hw_policy_t *p, uint64_t now_ns, int *kick, hw_action_t *act, int max);
const char *hw_state_name(int state);
#endif
