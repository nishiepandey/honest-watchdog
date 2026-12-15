/* hw_client.h — the three calls a process needs to be supervised by honestwd.
 *
 *   int coid = hw_client_register("ctrl", 300);   // once, after start (retries ~2 s)
 *   hw_client_progress(coid, ++work_counter);     // after each unit of REAL work
 *   hw_client_alive(coid, ++beat);                // optional liveness (shown, never trusted)
 *
 * Only the process that honestwd itself spawned under that name may register
 * (the supervisor checks the sender's pid). Progress must advance; a frozen or
 * replayed counter does not count. Header-only, QNX 8.0. */
#ifndef HW_CLIENT_H
#define HW_CLIENT_H
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include "honestwd.h"

static inline int hw_client_register(const char *name, uint32_t deadline_ms)
{
    int coid = -1;
    for (int tries = 0; tries < 40 && coid < 0; tries++) {
        coid = name_open(HW_SERVICE_NAME, 0);
        if (coid < 0) usleep(50000);
    }
    if (coid < 0) return -1;
    hw_register_msg_t reg = {.type = HW_MSG_REGISTER, .version = HW_PROTO_VERSION,
                             .pid = (uint32_t)getpid(), .deadline_ms = deadline_ms};
    snprintf(reg.name, sizeof reg.name, "%s", name);
    int idx = -1;
    if (MsgSend(coid, &reg, sizeof reg, &idx, sizeof idx) == -1) { name_close(coid); return -1; }
    return coid;
}

/* Pulses are non-blocking: a slow supervisor never stalls the caller. */
static inline int hw_client_progress(int coid, uint32_t counter)
{
    return MsgSendPulse(coid, -1, HW_PULSE_PROGRESS, (int)counter);
}

static inline int hw_client_alive(int coid, uint32_t seq)
{
    return MsgSendPulse(coid, -1, HW_PULSE_ALIVE, (int)seq);
}
#endif
