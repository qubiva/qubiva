FROM debian:bookworm-slim

# Install dependencies including AWS CLI prerequisites
RUN apt-get update -y && \
    apt-get install -y \
    wget \
    less \
    curl \
    jq \
    git \
    python3 \
    python3-pip \
    coreutils \
    apt-transport-https \
    lsb-release \
    gnupg \
    unzip \
    && rm -rf /var/lib/apt/lists/*

# Install AWS CLI
RUN curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o "awscliv2.zip" && \
    unzip awscliv2.zip && \
    ./aws/install && \
    rm -rf aws awscliv2.zip

# Install Azure CLI
RUN mkdir -p /etc/apt/keyrings && \
    curl -sLS https://packages.microsoft.com/keys/microsoft.asc | \
    gpg --dearmor | \
    tee /etc/apt/keyrings/microsoft.gpg > /dev/null && \
    chmod go+r /etc/apt/keyrings/microsoft.gpg && \
    AZ_REPO=$(lsb_release -cs) && \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/azure-cli/ $AZ_REPO main" | \
    tee /etc/apt/sources.list.d/azure-cli.list && \
    apt-get update && \
    apt-get install -y azure-cli && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Install Google Cloud SDK
# (package was renamed google-cloud-sdk -> google-cloud-cli; apt-key is deprecated)
RUN curl -sLS https://packages.cloud.google.com/apt/doc/apt-key.gpg | \
    gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg && \
    echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" | \
    tee /etc/apt/sources.list.d/google-cloud-sdk.list && \
    apt-get update -y && \
    apt-get install -y google-cloud-cli && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Postgres driver for run_discovery.py (per-resource-type discovery)
RUN pip3 install --no-cache-dir --break-system-packages 'psycopg[binary]==3.2.10'

# Create runner user and set up directories with correct permissions
# /home/steampipe is created so the powerpipe install script can write to it
RUN useradd -m -s /bin/bash runner && \
    mkdir -p /workspace /home/steampipe && \
    chown -R runner:runner /workspace /home/steampipe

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