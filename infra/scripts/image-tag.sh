#!/usr/bin/env bash
# Prints the tag of a service's newest image: the last commit on main that changed the service, as CI tags it.
# Prints nothing, and fails, when ECR does not have that image yet.
set -euo pipefail

# The same paths as the push trigger in .github/workflows/ci-<service>.yaml
case "${1:-}" in
  tug) paths=(tug protocol/json-schema) ;;
  brook) paths=(brook protocol/json-schema/conversation.json protocol/json-schema/conversation.v1.schema.json protocol/json-schema/reply-events.v1.schema.json) ;;
  *) echo "Usage: $0 tug|brook" >&2; exit 2 ;;
esac

cd "$(dirname "$0")/../.."
git fetch --quiet origin main
tag=$(git log origin/main --first-parent -1 --format=%H -- "${paths[@]}" ':!*.md' ':!*/docs/*' ':!*/doc/*')

aws ecr describe-images --region eu-north-1 --repository-name "stream-lines-$1" --image-ids imageTag="$tag" >/dev/null ||
  { echo "ECR has no $1 image tagged $tag. Wait for its CI run on main to finish." >&2; exit 1; }
echo "$tag"
