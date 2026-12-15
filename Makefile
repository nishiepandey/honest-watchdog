# Honest Watchdog build.
#   make test          host unit tests of the decision core (any C11 compiler)
#   make target        QNX 8.0 binaries (source tools/qnx/qnxenv.sh first)
#   make target VARIANT=gcc_ntoaarch64le ARCH=aarch64le
VARIANT ?= gcc_ntox86_64
ARCH    ?= x86_64
QCC     ?= qcc
OUT     := out/$(ARCH)
QFLAGS  := -V$(VARIANT) -std=gnu11 -Wall -Wextra -O2
CORE    := core/hw_policy.c
BINS    := $(OUT)/wdtd $(OUT)/honestwd $(OUT)/hwtask $(OUT)/hwfault $(OUT)/wdtop

.PHONY: test target clean
test: out/host/test_policy
	./out/host/test_policy
out/host/test_policy: tests/test_policy.c $(CORE) core/hw_policy.h include/honestwd.h
	@mkdir -p out/host
	$(CC) -std=c11 -Wall -Wextra -Werror -O2 -o $@ tests/test_policy.c $(CORE)

target: $(BINS)
	sha256sum $(BINS) > $(OUT)/SHA256SUMS
	@cat $(OUT)/SHA256SUMS
$(OUT)/wdtd: target/wdt/wdtd.c include/honestwd.h
	@mkdir -p $(OUT)
	$(QCC) $(QFLAGS) -o $@ $< -lpci
$(OUT)/honestwd: target/supervisor/honestwd.c $(CORE) include/honestwd.h core/hw_policy.h
	@mkdir -p $(OUT)
	$(QCC) $(QFLAGS) -o $@ $< $(CORE)
$(OUT)/hwtask: target/demo/hwtask.c include/honestwd.h
	@mkdir -p $(OUT)
	$(QCC) $(QFLAGS) -o $@ $<
$(OUT)/hwfault: target/tools/hwfault.c include/honestwd.h
	@mkdir -p $(OUT)
	$(QCC) $(QFLAGS) -o $@ $<
$(OUT)/wdtop: target/tools/wdtop.c $(CORE) include/honestwd.h
	@mkdir -p $(OUT)
	$(QCC) $(QFLAGS) -o $@ $< $(CORE)
clean:
	rm -rf out
