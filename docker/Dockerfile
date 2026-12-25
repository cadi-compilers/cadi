#
# zcode runner image.
#
# The workflow and the compiler it builds live in separate places (/workflow
# baked in, /project mounted, its own git history), and the harness is NOT a
# C compiler path: WITH_CC=0 leaves only as/ld, so the backend must emit
# assembly (the no-CC contract).
#
# zcode has no npm package: the runtime is a self-contained install the
# desktop app manages (~/.zcode: a shell wrapper + its own node + the agent
# bundle).  So the image only creates the *mount point* and a PATH symlink;
# run.sh mounts the host's ~/.zcode at /home/runner/.zcode (server + v2
# credentials together).  Credentials never enter an image layer, and the
# zcode version is whatever the host runtime is.
#
# Build context is the repository root (docker/lib.sh builds it for you):
#   docker build -f docker/Dockerfile -t compiler-workflow-zcode:latest .
#
# On a host whose registry DNS is restricted, override the base image:
#   docker build --build-arg BASE_IMAGE=<mirror>/library/debian:bookworm-slim ...
ARG BASE_IMAGE=debian:bookworm-slim
FROM ${BASE_IMAGE}

# Build toolchain + runtime + test runtime + measurement/profiling stack —
# the run must not install its own tools.  `gdb` is the post-mortem debugger
# for a crashed generated binary (backtraces, register dumps); it stays even
# with WITH_CC=0, because an assembly backend that crashes still needs one.
# `python3-dev` comes with the C compiler: a reference implementation that
# builds a native extension on first use (stock Triton compiles its launcher
# against Python.h before the first kernel runs) needs the headers as well as
# gcc, or every reference run fails and the referee counts every case invalid.
ARG WITH_CC=1
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-venv python3-numpy python3-pytest \
      git ca-certificates procps \
      binutils libc6-dev \
      util-linux \
      linux-perf valgrind strace hyperfine gdb \
      $([ "${WITH_CC}" = "1" ] && echo build-essential python3-dev || echo "") \
    && if [ "${WITH_CC}" = "0" ]; then \
         for c in gcc g++ cc clang c++ tcc; do \
           if command -v "$c" >/dev/null 2>&1; then \
             echo "WITH_CC=0 but $c is present in the image" >&2; exit 1; \
           fi; \
         done; \
         echo "verified: no C/C++ compiler in the image"; \
       else \
         command -v gcc >/dev/null 2>&1 || { echo "WITH_CC=1 but no gcc" >&2; exit 1; }; \
         py_inc="$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["include"])')"; \
         [ -f "$py_inc/Python.h" ] || { echo "WITH_CC=1 but no $py_inc/Python.h" >&2; exit 1; }; \
       fi \
    && rm -rf /var/lib/apt/lists/*

# The zcode harness: mount point + PATH symlink.  The symlink dangles until
# run.sh mounts the host runtime — the entrypoint verifies it with a clear
# error, so a wrong invocation fails loudly instead of mysteriously.
RUN useradd --create-home --shell /bin/bash runner \
  && ln -s /home/runner/.zcode/server/agents/glm/zcode-agent /usr/local/bin/zcode

# The workflow home (engine, skills, roles, zcode wiring) is baked in.
COPY . /workflow
ENV COMPILER_WORKFLOW_HOME=/workflow
RUN chmod +x /workflow/docker/entrypoint.sh /workflow/docker/run-workflow.sh

# The revision of the baked tree (docker/lib.sh compares it with the
# repository to decide whether a reused image is stale).  Declared after the
# toolchain layers: an ARG is visible to every later RUN, so declaring it
# earlier would reinstall the whole toolchain on every commit.
ARG WORKFLOW_REVISION=unknown
LABEL org.opencontainers.image.revision=${WORKFLOW_REVISION}

WORKDIR /project

# SETUP_ONLY=1 runs the project/git/state setup and exits (for smoke checks).
ENTRYPOINT ["bash", "/workflow/docker/entrypoint.sh"]
