#!/bin/bash
# Print the project version: the nearest tag reachable from HEAD (git describe)
# without its "v" prefix, or 0.0.0.dev0 when there is none.
#
# Usage: cicd/version.sh [-g <repo dir>] [-c] [-m]
#   -g  repository directory (default: .)
#   -c  append "-<short commit hash>"
#   -m  append "+<branch>.<local time as YYYYMMDDHHMMSS>"

REPO_DIR="."
COMMIT_HASH=false
METADATA=false

while getopts "g:cm" opt; do
    case $opt in
        g) REPO_DIR="$OPTARG" ;;
        c) COMMIT_HASH=true ;;
        m) METADATA=true ;;
        *) exit 1 ;;
    esac
done

cd "$REPO_DIR" || exit 1

VERSION=$(git describe --tags --abbrev=0 2>/dev/null || echo "0.0.0.dev0")

VERSION=${VERSION#v}

if [ "$COMMIT_HASH" = true ]; then
    COMMIT=$(git rev-parse --short HEAD)
    VERSION="$VERSION-$COMMIT"
fi

if [ "$METADATA" = true ]; then
    BRANCH=$(git rev-parse --abbrev-ref HEAD)
    TIMESTAMP=$(date +%Y%m%d%H%M%S)
    VERSION="$VERSION+$BRANCH.$TIMESTAMP"
fi

echo "$VERSION"
