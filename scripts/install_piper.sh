#!/usr/bin/env bash
# Installs Piper, a neural text-to-speech engine that runs on the Pi, and its voices into data/piper
# (kept out of Git and preserved by update.sh). Safe to run again: it skips what is already there.
#   ./scripts/install_piper.sh                       # the default voices
#   ./scripts/install_piper.sh en_US-ryan-medium     # specific voices
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$DIR/data/piper"
RELEASE="2023.11.14-2"
case "$(uname -m)" in
  aarch64|arm64) ARCH=aarch64; SHA=fea0fd2d87c54dbc7078d0f878289f404bd4d6eea6e7444a77835d1537ab88eb ;;
  armv7l)        ARCH=armv7l;  SHA=c6946fcd57c705ed1d4666ea880f80ba0bbbd14de62ecbdd13460baf3bac8e37 ;;
  x86_64)        ARCH=x86_64;  SHA=a50cb45f355b7af1f6d758c1b360717877ba0a398cc8cbe6d2a7a3a26e225992 ;;
  *) echo "Piper has no build for $(uname -m); the robot voice will be used."; exit 1 ;;
esac
VOICES="${*:-en_US-lessac-medium en_US-amy-medium en_US-ryan-medium}"
mkdir -p "$DEST/voices"

if [ ! -x "$DEST/piper/piper" ]; then
  echo "Downloading the Piper voice engine ($ARCH)..."
  curl -fL --retry 3 -o "$DEST/piper.tar.gz" \
    "https://github.com/rhasspy/piper/releases/download/$RELEASE/piper_linux_$ARCH.tar.gz"
  echo "$SHA  $DEST/piper.tar.gz" | sha256sum -c - || { rm -f "$DEST/piper.tar.gz"; echo "Checksum mismatch; not installing."; exit 1; }
  tar -xzf "$DEST/piper.tar.gz" -C "$DEST"
  rm -f "$DEST/piper.tar.gz"
fi

for v in $VOICES; do
  if ! [[ "$v" =~ ^[a-z]{2}_[A-Z]{2}-[a-z_]+-(x_low|low|medium|high)$ ]]; then
    echo "Skipping unknown voice name: $v"; continue
  fi
  lang="${v%%-*}"; family="${lang%%_*}"; rest="${v#*-}"; name="${rest%-*}"; quality="${rest##*-}"
  base="https://huggingface.co/rhasspy/piper-voices/resolve/main/$family/$lang/$name/$quality/$v"
  for ext in onnx onnx.json; do
    if [ ! -s "$DEST/voices/$v.$ext" ]; then
      echo "Downloading voice $v.$ext..."
      curl -fL --retry 3 -o "$DEST/voices/$v.$ext.part" "$base.$ext" && mv "$DEST/voices/$v.$ext.part" "$DEST/voices/$v.$ext"
    fi
  done
done

echo "Testing the voice..."
echo "Hello! Piper is ready." | "$DEST/piper/piper" --model "$DEST/voices/${VOICES%% *}.onnx" \
  --output_file "$DEST/test.wav" >/dev/null 2>&1 && echo "Piper works. Choose a voice in Parent > Settings > Voice." \
  || echo "Piper was downloaded but the test failed; the robot voice will be used. Run: $DEST/piper/piper --help"
rm -f "$DEST/test.wav"
