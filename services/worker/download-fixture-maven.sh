#!/bin/sh
# The fixture accepts only the pinned distribution bytes from Apache.
set -eu

archive=apache-maven-3.10.2-bin.tar.gz
output=${1:?provide a temporary archive path}
download() {
    curl --fail --silent --show-error --proto '=https' --retry 2 --max-time 60 --output "$output" "$1"
}

download "https://dlcdn.apache.org/maven/maven-3/3.10.2/binaries/$archive" ||
    download "https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/3.10.2/$archive"
expected=57d2db6b37e7582119137ade544557bba741b29e62109ef81539a2bdfd6d0e641fdd5d8edb014af1816d0510deac6fac8f347433b3a1aa36316ba85aa77b8119
if command -v sha512sum >/dev/null 2>&1; then
    printf '%s  %s\n' "$expected" "$output" | sha512sum -c -
else
    printf '%s  %s\n' "$expected" "$output" | shasum -a 512 -c -
fi
