#!/bin/sh
# The macOS icon file, from the master picture, with the tools every Mac has.
# Run from the repository root:  sh packaging/macos/icns.sh   ->  build/saudade.icns
set -e
master=packaging/icons/saudade-1024.png
set_dir=build/saudade.iconset
rm -rf "$set_dir"
mkdir -p "$set_dir"
for size in 16 32 128 256 512; do
  double=$((size * 2))
  sips -z "$size" "$size" "$master" --out "$set_dir/icon_${size}x${size}.png" >/dev/null
  sips -z "$double" "$double" "$master" --out "$set_dir/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$set_dir" -o build/saudade.icns
echo "build/saudade.icns"
