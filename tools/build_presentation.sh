#!/bin/sh
# Copyright 2026 Tomoya Fujita
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Render presentation/overview.md with Marp CLI into the files the README links to:
#   presentation/overview.html and presentation/overview.pdf.
# Usage: tools/build_presentation.sh
# It runs Marp CLI through npx when Node.js is installed, and otherwise through the
# marpteam/marp-cli container image with docker.
# Through npx the PDF needs a local Chrome, Edge, or Firefox; the container image
# brings its own browser.
# MARP_CLI_VERSION selects the Marp CLI release.
# Run it after every change to the deck or its images, and commit the results.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
version="${MARP_CLI_VERSION:-4.5.1}"
deck=presentation/overview.md

if command -v npx >/dev/null 2>&1; then
  runner=npx
elif command -v docker >/dev/null 2>&1; then
  runner=docker
else
  echo "Marp CLI needs npx (Node.js) or docker, and neither is installed" >&2
  exit 1
fi

marp() {
  if [ "$runner" = npx ]; then
    (cd "$root" && npx --yes "@marp-team/marp-cli@$version" "$@")
  else
    docker run --rm --init -v "$root:/home/marp/app" -e MARP_USER="$(id -u):$(id -g)" \
      "marpteam/marp-cli:v$version" "$@"
  fi
}

marp "$deck" -o presentation/overview.html
marp "$deck" --allow-local-files --pdf -o presentation/overview.pdf

echo "rendered presentation/overview.html and presentation/overview.pdf"
