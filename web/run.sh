#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
sources=("$root"/../engine/src/main/java/demo/*.java "$root"/src/main/java/reviewer/*.java)
main=reviewer.ReviewerServer
options=(-Dsun.net.httpserver.maxReqTime=10 -Djdk.httpserver.maxConnections=32)
if [[ "${1:-}" == --test ]]; then
  sources+=("$root"/src/test/java/reviewer/*.java)
  main=reviewer.ReviewerHttpTest
  options+=(-Djdk.httpclient.allowRestrictedHeaders=host)
  shift
fi
if command -v javac >/dev/null; then
  javac --release 21 -encoding UTF-8 -d "$build" "${sources[@]}"
else
  java -m jdk.compiler/com.sun.tools.javac.Main --release 21 -encoding UTF-8 -d "$build" "${sources[@]}"
fi
cp -R "$root/src/main/resources/ui" "$build/"
java "${options[@]}" -cp "$build" "$main" "$@"
