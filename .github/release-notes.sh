#!/usr/bin/env bash
# Print the release notes for a version: its CHANGELOG.md section, then how to get it.
# Usage: release-notes.sh v1.2.3
set -euo pipefail

version="${1#v}"
root="$(cd "$(dirname "$0")/.." && pwd)"

section="$(awk -v heading="## $version" '
  $0 == heading { found = 1; next }
  found && /^## / { exit }
  found { print }
' "$root/CHANGELOG.md")"

if [[ -z "${section//[[:space:]]/}" ]]; then
  echo "CHANGELOG.md has no notes under '## $version'" >&2
  exit 1
fi

# Image tags have no "v": release v1.2.3 is image tag 1.2.3
cat <<NOTES
$section

## Get this version

With the included \`docker-compose.yml\`:

\`\`\`bash
docker compose pull
docker compose up -d
\`\`\`

To stay on exactly this version, use these images:

\`\`\`
ghcr.io/trevor-viljoen/tablo-web-backend:$version
ghcr.io/trevor-viljoen/tablo-web-frontend:$version
\`\`\`
NOTES
