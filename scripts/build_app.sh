#!/bin/sh
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
project_dir=$(CDPATH= cd -- "$script_dir/.." && pwd)

if [ -x "$HOME/.cargo/bin/cargo" ]; then
    PATH="$HOME/.cargo/bin:$PATH"
    export PATH
fi

app_name="Direction Finder.app"
app_dir="$project_dir/dist/$app_name"
contents_dir="$app_dir/Contents"
binary="$project_dir/desktop/opener/target/release/direction-finder-opener"

cargo build --release --manifest-path "$project_dir/desktop/opener/Cargo.toml"

mkdir -p "$contents_dir/MacOS"
cp "$binary" "$contents_dir/MacOS/direction-finder-opener"
cp "$project_dir/desktop/opener/Info.plist" "$contents_dir/Info.plist"

printf 'Built: %s\n' "$app_dir"
