#!/bin/sh
# Build the task sandbox image and tag it by its own image id, so a rebuild never changes
# what a running deployment uses. Run on the Docker host:
#   sh sandbox/build.sh
# then set SANDBOX_IMAGE in .env to the printed tag. Needs GITEA_URL in .env.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
GITEA_URL=$(sed -n 's/^GITEA_URL=//p' "$HERE/../.env")
[ -n "$GITEA_URL" ] || { echo "set GITEA_URL in .env first" >&2; exit 1; }
docker build --build-arg "GITEA_URL=$GITEA_URL" -t claw-sandbox:local "$HERE"
ID=$(docker image inspect --format '{{.Id}}' claw-sandbox:local)
TAG=claw-sandbox:$(echo "$ID" | cut -c8-19)
docker tag claw-sandbox:local "$TAG"
echo "SANDBOX_IMAGE=$TAG"
