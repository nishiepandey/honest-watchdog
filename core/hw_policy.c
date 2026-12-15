#include "hw_policy.h"
#include <string.h>
#include <stdio.h>

#define MS(ns) ((ns) / 1000000ull)

const char *hw_state_name(int s)
{
    static const char *n[] = {"EMPTY", "STARTING", "HEALTHY", "STALLED", "DEAD", "RESTARTING", "FAILED"};
    return (s >= 0 && s <= HW_T_FAILED) ? n[s] : "?";
}

void hw_policy_init(hw_policy_t *p, int mode, uint32_t max_restarts)
{
    memset(p, 0, sizeof *p);
    p->mode = mode;
    p->max_restarts = max_restarts ? max_restarts : 3;
    if (p->max_restarts > HW_RESTART_RING) p->max_restarts = HW_RESTART_RING;
    p->window_ms = HW_RESTART_WINDOW_MS;
}

int hw_policy_add(hw_policy_t *p, const char *name, uint32_t deadline_ms, uint32_t grace_ms, uint64_t now_ns)
{
    if (p->ntasks >= HW_MAX_TASKS || deadline_ms == 0) return -1;
    hw_task_t *t = &p->task[p->ntasks];
    memset(t, 0, sizeof *t);
    snprintf(t->name, sizeof t->name, "%s", name);
    t->deadline_ms = deadline_ms;
    t->grace_ms = grace_ms ? grace_ms : 2000;
    t->state = HW_T_STARTING;
    t->state_since_ns = now_ns;
    return (int)p->ntasks++;
}

int hw_policy_find(const hw_policy_t *p, const char *name)
{
    for (size_t i = 0; i < p->ntasks; i++)
        if (strncmp(p->task[i].name, name, HW_NAME_MAX) == 0) return (int)i;
    return -1;
}

static void set_state(hw_task_t *t, int s, uint64_t now_ns)
{
    if (t->state != s) { t->state = s; t->state_since_ns = now_ns; }
}

void hw_policy_registered(hw_policy_t *p, int i, uint64_t now_ns)
{
    if (i < 0 || (size_t)i >= p->ntasks) return;
    hw_task_t *t = &p->task[i];
    t->have_progress = 0;      /* a new incarnation must prove progress afresh */
    if (t->state != HW_T_FAILED) set_state(t, HW_T_STARTING, now_ns);
}

int hw_policy_progress(hw_policy_t *p, int i, uint32_t counter, uint64_t now_ns)
{
    if (i < 0 || (size_t)i >= p->ntasks) return 0;
    hw_task_t *t = &p->task[i];
    if (t->state == HW_T_DEAD || t->state == HW_T_FAILED || t->state == HW_T_RESTARTING) return 0;
    /* Replayed or frozen counters are not progress (wrap-safe comparison). */
    if (t->have_progress && (int32_t)(counter - t->progress) <= 0) return 0;
    t->have_progress = 1;
    t->progress = counter;
    t->last_progress_ns = now_ns;
    set_state(t, HW_T_HEALTHY, now_ns);
    return 1;
}

void hw_policy_alive(hw_policy_t *p, int i, uint32_t seq)
{
    if (i >= 0 && (size_t)i < p->ntasks) p->task[i].alive_seq = seq;
}

void hw_policy_dead(hw_policy_t *p, int i, uint64_t now_ns)
{
    if (i < 0 || (size_t)i >= p->ntasks) return;
    hw_task_t *t = &p->task[i];
    if (t->state != HW_T_FAILED && t->state != HW_T_RESTARTING) set_state(t, HW_T_DEAD, now_ns);
}

void hw_policy_restarted(hw_policy_t *p, int i, uint64_t now_ns)
{
    if (i < 0 || (size_t)i >= p->ntasks) return;
    hw_task_t *t = &p->task[i];
    t->restarts++;
    t->restart_ns[t->restart_idx++ % HW_RESTART_RING] = now_ns;
    t->have_progress = 0;
    set_state(t, HW_T_RESTARTING, now_ns);
}

static uint32_t recent_restarts(const hw_policy_t *p, const hw_task_t *t, uint64_t now_ns)
{
    uint32_t n = 0;
    for (int k = 0; k < HW_RESTART_RING; k++)
        if (t->restart_ns[k] && now_ns - t->restart_ns[k] <= (uint64_t)p->window_ms * 1000000ull) n++;
    return n;
}

static void escalate(hw_policy_t *p, const char *why)
{
    if (!p->escalated) {
        p->escalated = 1;
        snprintf(p->reason, sizeof p->reason, "%s", why);
    }
}

int hw_policy_tick(hw_policy_t *p, uint64_t now_ns, int *kick, hw_action_t *act, int max)
{
    int n = 0;
    int all_ok = 1;
    for (size_t i = 0; i < p->ntasks; i++) {
        hw_task_t *t = &p->task[i];
        uint64_t in_state_ms = MS(now_ns - t->state_since_ns);
        switch (t->state) {
        case HW_T_HEALTHY:
            if (MS(now_ns - t->last_progress_ns) > t->deadline_ms) {
                set_state(t, HW_T_STALLED, now_ns);
            } else {
                break;
            }
            /* fall through */
        case HW_T_STALLED:
        case HW_T_DEAD:
            all_ok = 0;
            if (p->mode == HW_MODE_NAIVE) break;          /* naive mode never acts */
            if (recent_restarts(p, t, now_ns) >= p->max_restarts) {
                const char *how = t->state == HW_T_DEAD ? "dying" : "stalling";
                set_state(t, HW_T_FAILED, now_ns);
                char why[64];
                snprintf(why, sizeof why, "%s: %u restarts in %us, still %s", t->name,
                         recent_restarts(p, t, now_ns), (p->window_ms + 999) / 1000, how);
                escalate(p, why);
                if (n < max) { act[n].kind = HW_ACT_ESCALATE; act[n].task = (int)i;
                               snprintf(act[n].why, sizeof act[n].why, "%s", why); n++; }
            } else if (n < max) {
                act[n].kind = HW_ACT_RESTART; act[n].task = (int)i;
                snprintf(act[n].why, sizeof act[n].why, "%s %s",
                         t->name, t->state == HW_T_DEAD ? "died" : "made no progress");
                n++;
            }
            break;
        case HW_T_STARTING:
        case HW_T_RESTARTING:
            /* Bounded recovery: kicks continue only within the grace window. */
            if (in_state_ms > t->grace_ms) {
                set_state(t, HW_T_STALLED, now_ns);
                all_ok = 0;
                if (p->mode == HW_MODE_HONEST && n < max) {
                    if (recent_restarts(p, t, now_ns) >= p->max_restarts) {
                        set_state(t, HW_T_FAILED, now_ns);
                        char why[64];
                        snprintf(why, sizeof why, "%s never recovered after %u restarts", t->name, t->restarts);
                        escalate(p, why);
                        act[n].kind = HW_ACT_ESCALATE; act[n].task = (int)i;
                        snprintf(act[n].why, sizeof act[n].why, "%s", why); n++;
                    } else {
                        act[n].kind = HW_ACT_RESTART; act[n].task = (int)i;
                        snprintf(act[n].why, sizeof act[n].why, "%s missed start grace", t->name); n++;
                    }
                }
            }
            break;
        case HW_T_FAILED:
            all_ok = 0;
            break;
        default:
            break;
        }
    }
    if (p->mode == HW_MODE_NAIVE) {
        *kick = 1;                       /* the anti-pattern: kick because the kicker runs */
    } else {
        /* Honest: kick while every task is healthy or inside a bounded restart;
         * never again once escalated this boot. */
        int recovering_ok = 1;
        for (size_t i = 0; i < p->ntasks; i++) {
            int s = p->task[i].state;
            if (!(s == HW_T_HEALTHY || s == HW_T_STARTING || s == HW_T_RESTARTING)) recovering_ok = 0;
        }
        (void)all_ok;
        *kick = !p->escalated && recovering_ok;
        /* A stalled/dead task that is being restarted this tick is inside the
         * bounded ladder: allow the kick so the restart can complete. */
        if (!p->escalated && !recovering_ok && n > 0) {
            int only_restarts = 1;
            for (int k = 0; k < n; k++) if (act[k].kind != HW_ACT_RESTART) only_restarts = 0;
            *kick = only_restarts;
        }
    }
    if (*kick) p->kicks_sent++; else p->kicks_withheld++;
    return n;
}
