/*
 * insn_count — a QEMU TCG plugin for deterministic per-operator measurement.
 *
 * Counts dynamically executed guest instructions, split into three classes
 * for RISC-V:
 *   vector : OP-V (major opcode 0x57) and vector loads/stores (LOAD-FP 0x07 /
 *            STORE-FP 0x27 with width field 0, 5, 6 or 7; RVV 1.0 §7.3);
 *   ime    : custom-1 (major opcode 0x2B), where the SpacemiT IME v0.6
 *            instructions are encoded (ime-v0.6.md chapter 8);
 *   total  : every executed instruction, compressed ones included.
 *
 * Counts are kept per vCPU (in linux-user, one vCPU per guest thread), so the
 * busiest thread's count approximates the critical path of a multi-threaded
 * run.  Every executed translation block is also written out with its symbol,
 * which is the profile.
 *
 * Arguments:  out=<path>   (required; the report file)
 *
 * Report format (text, one record per line):
 *   # insn_count v1
 *   vcpu <index> <total> <vector> <ime>
 *   tb <pc-hex> <execs> <insns> <vector> <ime> <symbol|->
 *
 * QEMU's own instruction count is not a cycle count: it ignores latency,
 * memory and issue width.  It is a deterministic proxy, used because QEMU wall
 * time does not model the A100 either.
 */
#include <inttypes.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <qemu-plugin.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

#define MAX_VCPUS 256

enum { C_TOTAL, C_VECTOR, C_IME, C_N };

struct tb_rec {
    uint64_t pc;
    uint64_t execs;
    uint32_t cls[C_N];
    const char *symbol;
    struct tb_rec *next;
};

static struct tb_rec *records;
static pthread_mutex_t records_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t vcpu_counts[MAX_VCPUS][C_N];
static unsigned int max_vcpu_seen;
static char *out_path;

static int classify(const uint8_t *bytes, size_t size)
{
    if (size < 4) {
        return C_TOTAL;
    }
    uint32_t word = (uint32_t)bytes[0] | ((uint32_t)bytes[1] << 8) |
                    ((uint32_t)bytes[2] << 16) | ((uint32_t)bytes[3] << 24);
    uint32_t opcode = word & 0x7f;
    uint32_t width = (word >> 12) & 0x7;
    if (opcode == 0x57) {
        return C_VECTOR;
    }
    if ((opcode == 0x07 || opcode == 0x27) &&
        (width == 0 || width == 5 || width == 6 || width == 7)) {
        return C_VECTOR;
    }
    if (opcode == 0x2b) {
        return C_IME;
    }
    return C_TOTAL;
}

static void vcpu_tb_exec(unsigned int vcpu_index, void *udata)
{
    struct tb_rec *rec = udata;
    __atomic_fetch_add(&rec->execs, 1, __ATOMIC_RELAXED);
    if (vcpu_index < MAX_VCPUS) {
        /* Each vCPU index is only ever written by its own thread. */
        vcpu_counts[vcpu_index][C_TOTAL] += rec->cls[C_TOTAL];
        vcpu_counts[vcpu_index][C_VECTOR] += rec->cls[C_VECTOR];
        vcpu_counts[vcpu_index][C_IME] += rec->cls[C_IME];
        unsigned int seen = __atomic_load_n(&max_vcpu_seen, __ATOMIC_RELAXED);
        while (vcpu_index + 1 > seen &&
               !__atomic_compare_exchange_n(&max_vcpu_seen, &seen, vcpu_index + 1,
                                            false, __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
        }
    }
}

static void vcpu_tb_trans(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
    struct tb_rec *rec = calloc(1, sizeof(*rec));
    if (!rec) {
        return;
    }
    size_t n = qemu_plugin_tb_n_insns(tb);
    rec->pc = qemu_plugin_tb_vaddr(tb);
    for (size_t i = 0; i < n; i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        uint8_t bytes[4] = {0};
        size_t size = qemu_plugin_insn_size(insn);
        qemu_plugin_insn_data(insn, bytes, size < 4 ? size : 4);
        int cls = classify(bytes, size);
        rec->cls[C_TOTAL]++;
        if (cls != C_TOTAL) {
            rec->cls[cls]++;
        }
        if (i == 0) {
            rec->symbol = qemu_plugin_insn_symbol(insn);
        }
    }
    pthread_mutex_lock(&records_lock);
    rec->next = records;
    records = rec;
    pthread_mutex_unlock(&records_lock);
    qemu_plugin_register_vcpu_tb_exec_cb(tb, vcpu_tb_exec, QEMU_PLUGIN_CB_NO_REGS, rec);
}

static void plugin_exit(qemu_plugin_id_t id, void *p)
{
    FILE *out = fopen(out_path, "w");
    if (!out) {
        return;
    }
    fprintf(out, "# insn_count v1\n");
    unsigned int vcpus = __atomic_load_n(&max_vcpu_seen, __ATOMIC_RELAXED);
    for (unsigned int v = 0; v < vcpus; v++) {
        fprintf(out, "vcpu %u %" PRIu64 " %" PRIu64 " %" PRIu64 "\n", v,
                vcpu_counts[v][C_TOTAL], vcpu_counts[v][C_VECTOR], vcpu_counts[v][C_IME]);
    }
    pthread_mutex_lock(&records_lock);
    for (struct tb_rec *rec = records; rec; rec = rec->next) {
        uint64_t execs = __atomic_load_n(&rec->execs, __ATOMIC_RELAXED);
        if (!execs) {
            continue;
        }
        fprintf(out, "tb 0x%" PRIx64 " %" PRIu64 " %u %u %u %s\n", rec->pc, execs,
                rec->cls[C_TOTAL], rec->cls[C_VECTOR], rec->cls[C_IME],
                rec->symbol && *rec->symbol ? rec->symbol : "-");
    }
    pthread_mutex_unlock(&records_lock);
    fclose(out);
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                           int argc, char **argv)
{
    for (int i = 0; i < argc; i++) {
        if (strncmp(argv[i], "out=", 4) == 0) {
            out_path = strdup(argv[i] + 4);
        }
    }
    if (!out_path) {
        fprintf(stderr, "insn_count: out=<path> is required\n");
        return -1;
    }
    qemu_plugin_register_vcpu_tb_trans_cb(id, vcpu_tb_trans);
    qemu_plugin_register_atexit_cb(id, plugin_exit, NULL);
    return 0;
}
