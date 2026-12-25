# Base image pinned by digest so rebuilds start from the same OS layer.
# To update: docker buildx imagetools inspect debian:bookworm-slim  (then rerun the compatibility check)
FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c

# No cloud CLIs: the query engine plugins talk to AWS, Azure and GCP directly using the
# credentials in the connection files the runner writes.
RUN apt-get update -y && \
    apt-get install -y --no-install-recommends \
    ca-certificates \
    wget \
    less \
    curl \
    jq \
    git \
    python3 \
    python3-pip \
    coreutils \
    && rm -rf /var/lib/apt/lists/*

# Postgres driver for run_discovery.py (per-resource-type discovery)
RUN pip3 install --no-cache-dir --break-system-packages 'psycopg[binary]==3.2.10'

# Create runner user and set up directories with correct permissions
RUN useradd -m -s /bin/bash runner && \
    mkdir -p /workspace && \
    chown -R runner:runner /workspace

# Switch to runner user
USER runner
WORKDIR /home/runner

# Set environment variables - IMPORTANT: Point to home directory
ENV STEAMPIPE_UPDATE_CHECK=false \
    STEAMPIPE_TELEMETRY=none \
    POWERPIPE_UPDATE_CHECK=false \
    POWERPIPE_TELEMETRY=none \
    HOME="/home/runner" \
    STEAMPIPE_INSTALL_DIR="/home/runner" \
    STEAMPIPE_HOME="/home/runner/.steampipe" \
    PATH="/home/runner/bin:$PATH"

# Create necessary directories
RUN mkdir -p /home/runner/output && \
    mkdir -p /home/runner/bin && \
    mkdir -p /home/runner/.steampipe

# Engines, plugins and mods at the versions in bundle.json, installed at build time so
# jobs don't download anything (official release tarballs, no install scripts).
COPY --chown=runner:runner bundle.json /home/runner/bundle.json
RUN set -e; B=/home/runner/bundle.json; \
    curl -fsSL "https://github.com/turbot/steampipe/releases/download/$(jq -r .steampipe $B)/steampipe_linux_amd64.tar.gz" \
      | tar -xz -C /home/runner/bin && mv /home/runner/bin/steampipe /home/runner/bin/sp; \
    curl -fsSL "https://github.com/turbot/powerpipe/releases/download/$(jq -r .powerpipe $B)/powerpipe.linux.amd64.tar.gz" \
      | tar -xz -C /home/runner/bin && mv /home/runner/bin/powerpipe /home/runner/bin/pp; \
    sp --version; pp --version
# Plugins; the first service start also downloads and initialises the embedded database.
# Default connection files written by the install are removed: jobs write their own.
RUN set -e; \
    sp plugin install $(jq -r '.plugins | to_entries[] | "\(.key)@\(.value)"' /home/runner/bundle.json); \
    sp service start && sp service stop --force; \
    rm -f /home/runner/config/*.spc
# Mods, in one workspace that auto benchmarks run from
RUN set -e; mkdir -p /home/runner/mods && cd /home/runner/mods && pp mod init; \
    pp mod install $(jq -r '.mods | to_entries[] | "\(.key)@\(.value)"' /home/runner/bundle.json)

# Copy runner script
COPY --chown=runner:runner runner.sh run_discovery.py /home/runner/
RUN chmod +x /home/runner/runner.sh

# Expose query engine ports and add shared memory size
EXPOSE 9193 9194

# Run with increased shared memory
ENTRYPOINT ["/home/runner/runner.sh"]