#!/usr/bin/env bash
# Writes the GitHub release notes for a version tag to stdout.
#   .github/scripts/release-notes.sh v0.4.0 > release-notes.md
# Two clearly separate paths (try the demo, or install for real); details live in the README.
set -euo pipefail

VERSION="$1"                 # e.g. v0.4.0
CHART_VERSION="${VERSION#v}" # Helm chart versions have no "v"
REPO_URL="https://github.com/qubiva/qubiva"
README="$REPO_URL/blob/$VERSION/README.md"

PREVIOUS_TAG=$(git describe --tags --abbrev=0 "$VERSION^" 2>/dev/null || true)
if [[ -n "$PREVIOUS_TAG" ]]; then
  CHANGES=$(git log --no-merges --pretty=format:'- %s' "$PREVIOUS_TAG..$VERSION" | head -40)
  COMPARE="[All changes since $PREVIOUS_TAG]($REPO_URL/compare/$PREVIOUS_TAG...$VERSION)"
else
  CHANGES="- Initial release"
  COMPARE=""
fi

cat <<EOF
Pick **one** of the two options below. They are separate: the demo does not need Kubernetes, and the Kubernetes install does not need the demo.

## Option 1: Try the demo (no Kubernetes, no cloud account)

Sample data only. It never connects to real cloud accounts or runs real infrastructure changes.

**Easiest:** open it in GitHub Codespaces from the [README]($README#try-the-demo), nothing to install.

**Or on your own machine** (needs Docker and Git):

\`\`\`bash
git clone $REPO_URL.git
cd qubiva
docker compose up
\`\`\`

Then open http://localhost and sign in with \`admin@qubiva.local\` / \`Demo@2026\`.

## Option 2: Install on Kubernetes (real use)

Connects to your real AWS, Azure or GCP accounts. Helm downloads all images itself; you don't need to pull anything first.

\`\`\`bash
helm install qubiva oci://ghcr.io/qubiva/charts/qubiva --version $CHART_VERSION \\
  --namespace qubiva --create-namespace
\`\`\`

Already installed? Upgrade instead:

\`\`\`bash
helm upgrade qubiva oci://ghcr.io/qubiva/charts/qubiva --version $CHART_VERSION --namespace qubiva
\`\`\`

Next steps (open the dashboard, get the admin password, ingress, your own encryption key): [README, Deploy on Kubernetes]($README#deploy-on-kubernetes-full-deployment).
Cloud permissions the scanning credentials need: [docs/cloud-permissions.md]($REPO_URL/blob/$VERSION/docs/cloud-permissions.md).

## What changed

$CHANGES

$COMPARE

<details>
<summary>Images in this release (for mirroring or air-gapped installs; Helm pulls these for you)</summary>

\`\`\`text
ghcr.io/qubiva/qubiva:$VERSION
ghcr.io/qubiva/qubiva-discovery-runner:$VERSION
ghcr.io/qubiva/qubiva-iac-runner:$VERSION
\`\`\`

</details>
EOF
