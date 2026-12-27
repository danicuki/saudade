#!/bin/sh
# Draws the app icon (the mark of src/contacts/web/static/icon.svg on a paper-coloured tile)
# at the sizes the installers need. Needs ImageMagick 7 (`magick`). Run from this folder:
#   sh make.sh
# Writes saudade-1024.png (the master; the macOS build makes the .icns from it) and saudade.ico.
set -e
cd "$(dirname "$0")"
magick -background none -density 1536 saudade.svg -resize 1024x1024 saudade-1024.png
magick saudade-1024.png -define icon:auto-resize=256,128,64,48,32,24,16 saudade.ico
