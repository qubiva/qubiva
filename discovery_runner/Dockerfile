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

# Tested versions of the Turbot tools (version numbers only). Steampipe, Powerpipe,
# plugins and mods are NOT part of this image: runner.sh downloads the official
# releases from Turbot at run time. Never install or copy them here (see
# THIRD-PARTY-LICENSES.md); the compatibility check fails the build if they appear.
COPY --chown=runner:runner bundle.json /home/runner/bundle.json

# Copy runner script
COPY --chown=runner:runner runner.sh run_discovery.py /home/runner/
RUN chmod +x /home/runner/runner.sh

# Expose query engine ports and add shared memory size
EXPOSE 9193 9194

# Run with increased shared memory
ENTRYPOINT ["/home/runner/runner.sh"]