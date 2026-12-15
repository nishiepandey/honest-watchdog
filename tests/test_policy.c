/* Host unit tests for the Honest Watchdog decision core (core/hw_policy.c).
 * Build+run: make test   (plain cc, no QNX needed) */
#include "../core/hw_policy.h"
#include <stdio.h>
#include <string.h>

static int fails, checks;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; printf("FAIL %s:%d %s\n", __FILE__, __LINE__, msg); } } while (0)
#define MSN(x) ((uint64_t)(x) * 1000000ull)

static int tick(hw_policy_t *p, uint64_t now, int *kick, hw_action_t *a) { return hw_policy_tick(p, now, kick, a, 8); }

static void healthy_kicks(void)
{
    hw_policy_t p; hw_action_t a[8]; int kick;
    hw_policy_init(&p, HW_MODE_HONEST, 3);
    int t = hw_policy_add(&p, "ctrl", 300, 2000, 0);
    hw_policy_registered(&p, t, 0);
    CHECK(tick(&p, MSN(100), &kick, a) == 0 && kick == 1, "starting task inside grace may be kicked");
    for (uint32_t c = 1, ms = 100; ms <= 2000; ms += 100, c++) {
        CHECK(hw_policy_progress(&p, t, c, MSN(ms)) == 1, "advancing progress accepted");
        CHECK(tick(&p, MSN(ms), &kick, a) == 0 && kick == 1, "healthy -> kick");
    }
    CHECK(p.task[t].state == HW_T_HEALTHY, "state healthy");
}

static void alive_is_not_progress(void)
{
    hw_policy_t p; hw_action_t a[8]; int kick;
    hw_policy_init(&p, HW_MODE_HONEST, 3);
    int t = hw_policy_add(&p, "ctrl", 300, 2000, 0);
    hw_policy_registered(&p, t, 0);
    hw_policy_progress(&p, t, 1, MSN(10));
    /* main loop deadlocks; heartbeat thread keeps sending ALIVE */
    int restarted = 0;
    for (uint32_t ms = 100, s = 1; ms <= 1000; ms += 100, s++) {
        hw_policy_alive(&p, t, s);
        int n = tick(&p, MSN(ms), &kick, a);
        if (n && a[0].kind == HW_ACT_RESTART) { restarted = (int)ms; break; }
    }
    CHECK(restarted > 300 && restarted <= 400, "stall detected at first tick after deadline");
    CHECK(kick == 1, "kick allowed while the bounded restart starts");
}

static void frozen_counter_rejected(void)
{
    hw_policy_t p; hw_action_t a[8]; int kick;
    hw_policy_init(&p, HW_MODE_HONEST, 3);
    int t = hw_policy_add(&p, "ctrl", 300, 2000, 0);
    hw_policy_registered(&p, t, 0);
    CHECK(hw_policy_progress(&p, t, 5, MSN(10)) == 1, "first");
    CHECK(hw_policy_progress(&p, t, 5, MSN(200)) == 0, "same counter is not progress");
    CHECK(hw_policy_progress(&p, t, 4, MSN(250)) == 0, "older counter is not progress");
    int n = tick(&p, MSN(400), &kick, a);
    CHECK(n == 1 && a[0].kind == HW_ACT_RESTART, "frozen counter -> restart");
    /* wrap-around still advances */
    hw_policy_t q; hw_policy_init(&q, HW_MODE_HONEST, 3);
    int u = hw_policy_add(&q, "w", 300, 2000, 0); hw_policy_registered(&q, u, 0);
    hw_policy_progress(&q, u, 0xFFFFFFFFu, MSN(1));
    CHECK(hw_policy_progress(&q, u, 2, MSN(2)) == 1, "wrap-safe");
}

static void naive_mode_is_fooled(void)
{
    hw_policy_t p; hw_action_t a[8]; int kick;
    hw_policy_init(&p, HW_MODE_NAIVE, 3);
    int t = hw_policy_add(&p, "ctrl", 300, 2000, 0);
    hw_policy_registered(&p, t, 0);
    hw_policy_progress(&p, t, 1, MSN(10));
    int kicks = 0;
    for (uint32_t ms = 100; ms <= 60000; ms += 100) { tick(&p, MSN(ms), &kick, a); kicks += kick; }
    CHECK(kicks == 600, "naive kicks every period for 60 s of hang");
    CHECK(p.task[t].state == HW_T_STALLED, "naive still *knows* it is stalled but does nothing");
}

static void crash_loop_escalates_and_sticks(void)
{
    hw_policy_t p; hw_action_t a[8]; int kick;
    hw_policy_init(&p, HW_MODE_HONEST, 3);
    int t = hw_policy_add(&p, "ctrl", 300, 1500, 0);
    hw_policy_registered(&p, t, 0);
    uint64_t now = MSN(10);
    hw_policy_progress(&p, t, 1, now);
    int escalated_at = -1;
    for (int round = 0; round < 6 && escalated_at < 0; round++) {
        now += MSN(50);
        hw_policy_dead(&p, t, now);
        int n = tick(&p, now, &kick, a);
        CHECK(n == 1, "one action per death");
        if (a[0].kind == HW_ACT_ESCALATE) { escalated_at = round; break; }
        CHECK(kick == 1, "kick while restarting inside the ladder");
        hw_policy_restarted(&p, t, now);
        now += MSN(100);
        hw_policy_registered(&p, t, now);
    }
    CHECK(escalated_at == 3, "escalate on the 4th death within the window (3 restarts used)");
    CHECK(kick == 0 && p.escalated, "escalation withholds the kick");
    hw_policy_registered(&p, t, now + MSN(5));
    hw_policy_progress(&p, t, 99, now + MSN(10));
    tick(&p, now + MSN(100), &kick, a);
    CHECK(kick == 0, "escalation is sticky for this boot even if the task recovers");
    CHECK(strstr(p.reason, "ctrl") != NULL, "reason names the task");
    CHECK(strstr(p.reason, "still dying") != NULL, "reason says how it failed");
}

static void restart_must_prove_progress(void)
{
    hw_policy_t p; hw_action_t a[8]; int kick;
    hw_policy_init(&p, HW_MODE_HONEST, 3);
    int t = hw_policy_add(&p, "ctrl", 300, 1000, 0);
    hw_policy_registered(&p, t, 0);
    hw_policy_progress(&p, t, 1, MSN(10));
    hw_policy_dead(&p, t, MSN(20));
    tick(&p, MSN(100), &kick, a);
    hw_policy_restarted(&p, t, MSN(100));
    CHECK(hw_policy_progress(&p, t, 50, MSN(150)) == 0, "no progress accepted before re-registration");
    hw_policy_registered(&p, t, MSN(200));
    /* registers but never progresses: grace expires -> another restart, not silence */
    int n = tick(&p, MSN(1300), &kick, a);
    CHECK(n == 1 && a[0].kind == HW_ACT_RESTART, "missed grace -> restart");
}

static void other_tasks_unaffected(void)
{
    hw_policy_t p; hw_action_t a[8]; int kick;
    hw_policy_init(&p, HW_MODE_HONEST, 3);
    int c = hw_policy_add(&p, "ctrl", 300, 2000, 0), s = hw_policy_add(&p, "sensor", 500, 2000, 0);
    hw_policy_registered(&p, c, 0); hw_policy_registered(&p, s, 0);
    hw_policy_progress(&p, c, 1, MSN(10)); hw_policy_progress(&p, s, 1, MSN(10));
    hw_policy_progress(&p, s, 2, MSN(400));
    int n = tick(&p, MSN(400), &kick, a);
    CHECK(n == 1 && a[0].task == c, "only the stalled task is restarted");
    CHECK(p.task[s].state == HW_T_HEALTHY, "sensor stays healthy");
}

int main(void)
{
    healthy_kicks();
    alive_is_not_progress();
    frozen_counter_rejected();
    naive_mode_is_fooled();
    crash_loop_escalates_and_sticks();
    restart_must_prove_progress();
    other_tasks_unaffected();
    printf("%s: %d checks, %d failures\n", fails ? "FAIL" : "PASS", checks, fails);
    return fails ? 1 : 0;
}
