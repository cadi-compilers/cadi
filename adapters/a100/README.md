# A100 profile adapter

This project-side adapter turns a declared CPU experiment into the generic
evidence consumed by `profile-to-compiler-pass`.  It is deliberately
configuration driven: the compiler may use any IR names, serialization, pass
manager, or runner.  The adapter records those files and commands without
assuming their structure.

Use verified K3 A100 execution resources and retain tool versions, counter
events, commands and program identities in project evidence. Collection through
`adapters/shard.py --cores` distributes cases across explicitly selected resource
sets; it does not prove generated-code parallelism. Keep collection interference
out of comparable latency results. Profiling applies only within the project's
performance scope and cannot replace full correctness comparisons.

The adapter can run a declared `perf` counter command or another project
profile tool, and can consume retained counter/report files offline.  It emits:

* `PROFILE_MANIFEST.json` — report instances and normalized observations;
* `IR_SNAPSHOT.json` — hashes and metadata for configured IR exports;
* `PASS_CATALOG.json` and `PASS_TRACE.json` — configured and observed pass data;
* `OPTIMIZATION_RECOMMENDATION.json` — evidence-backed optimization classes.

The recommendation is intentionally one level above a concrete pass.  It says
what to investigate (memory locality, control flow, instruction parallelism,
instruction reduction, or a hot region) and tells the next task to inspect the
current IR before writing a project-specific pass contract.  It never assumes
that a later experiment has the same IR as an older experiment.

## Configuration

Copy [`config.example.json`](config.example.json) into the compiler project
and replace every project-specific path and command.  Relative paths are
resolved from `project_root` (which itself is resolved from the config file).

```sh
python3 -m adapters.a100.adapter --config path/to/a100-profile.json preflight
python3 -m adapters.a100.adapter --config path/to/a100-profile.json campaign \
  --output-dir evidence/profile-round-1 --collect
python3 -m adapters.a100.adapter --config path/to/a100-profile.json collect \
  --output-dir evidence/profile-round-1
python3 -m adapters.a100.adapter --config path/to/a100-profile.json normalize \
  --output-dir evidence/profile-round-1 \
  --output evidence/profile-round-1/PROFILE_MANIFEST.json
python3 -m adapters.a100.adapter --config path/to/a100-profile.json attribute \
  --output evidence/profile-round-1/ATTRIBUTION.json
```

`commands.profile` is preferred; `commands.fallback` is attempted only when
no preferred command succeeds.  Commands are argv lists by default.  A
command may be an object with `command` and `shell: true`, but shell execution
should be reserved for a project-declared wrapper.  The placeholders
`{project_root}`, `{output_dir}`, `{artifact}`, `{artifact_path}`,
`{workload_id}`, and `{config}` are available.

`ir.files`/`ir.globs` and `pass_trace.files`/`pass_trace.globs` are opaque
project exports.  Set a `stage` in the file entry if the project has a stage
name; do not rename an IR representation to fit this adapter.  A pass catalog
entry can carry any project metadata, while the trace parser preserves JSON
records or configured text matches.

Report paths may use the `{output_dir}` placeholder.  During a `campaign`,
the adapter resolves it to the campaign output directory; otherwise report
paths are resolved relative to `project_root`.  A checked source map may be
declared under `profiler.attribution.source_map`, but it is accepted as a
mapping only when it carries `checked: true`, the current generated artifact
digest, the current IR export digest, and non-empty `entries` (or a retained
mapping file `path`).  A free-form `status: mapped` value does not raise
attribution precision.

When `collect` and `normalize` run separately, pass the same `--output-dir`
to both. Normalization reads the retained `COLLECTION.json`, rejects reports
from a failed collection, and verifies their recorded digests. A successful
command must create or rewrite the configured reports: freshness is checked
against file metadata captured before collection, including nanosecond change
times, so rewriting identical contents is allowed and an untouched recent
report is rejected. Report checks apply to profile/fallback commands; ordinary
run and benchmark commands do not require profile reports.

When more than one report is configured, each report entry must carry an
`identity` object containing at least `workload_id` and `invocation_id` (or a
stable `instance_id`). This prevents a glob from combining reports from
different experiments. `profiler.allow_unscoped_reports: true` is an explicit
escape hatch for a project that has independently proven that all configured
reports belong to the same invocation.

## Offline parsing

`normalize` parses `perf stat -x,` output, comma-delimited counter output, and
JSON/JSONL records.  It preserves unsupported, missing, parse-error,
collection-error, and zero values as different statuses.  Text report lines
with children/self percentages (such as a retained `perf report --stdio`
file) are retained as sampled observations, but they are only low-confidence
evidence.  A fallback command can retain wall-clock output when counter
collection is unavailable; the adapter reports that output as a raw artifact
until the project declares a parser for its metrics.
No observation is silently changed to zero.

The adapter has no dependency on a historical experiment directory.  A fixture
should provide its own tiny artifact, report, IR dump, and pass trace.

The counter command and event names remain project declarations. The parser is
compatible with the delimited output described by the Linux [`perf stat`
manual](https://man7.org/linux/man-pages/man1/perf-stat.1.html); record the
installed tool version and exact command in the project configuration.
