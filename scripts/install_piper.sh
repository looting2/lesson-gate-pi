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

# Preferred: the current Piper (pip package "piper-tts") in Lesson Gate's own Python environment.
# It reads both older and newer voices. The older standalone release below is only a fallback.
PIPER=""
if [ -x "$DIR/.venv/bin/pip" ] && "$DIR/.venv/bin/pip" install --upgrade "piper-tts>=1.8,<2"; then
  PIPER="$DIR/.venv/bin/piper"
elif [ ! -x "$DEST/piper/piper" ]; then
  echo "Downloading the older Piper release ($ARCH)..."
  curl -fL --retry 3 -o "$DEST/piper.tar.gz" \
    "https://github.com/rhasspy/piper/releases/download/$RELEASE/piper_linux_$ARCH.tar.gz"
  echo "$SHA  $DEST/piper.tar.gz" | sha256sum -c - || { rm -f "$DEST/piper.tar.gz"; echo "Checksum mismatch; not installing."; exit 1; }
  tar -xzf "$DEST/piper.tar.gz" -C "$DEST"
  rm -f "$DEST/piper.tar.gz"
fi
[ -n "$PIPER" ] || PIPER="$DEST/piper/piper"
echo "Using Piper at $PIPER"

FAILED=""
for v in $VOICES; do
  if ! [[ "$v" =~ ^[a-z]{2}_[A-Z]{2}-[a-z_]+-(x_low|low|medium|high)$ ]]; then
    echo "Skipping unknown voice name: $v"; continue
  fi
  lang="${v%%-*}"; family="${lang%%_*}"; rest="${v#*-}"; name="${rest%-*}"; quality="${rest##*-}"
  base="https://huggingface.co/rhasspy/piper-voices/resolve/main/$family/$lang/$name/$quality/$v"
  for ext in onnx onnx.json; do
    if [ ! -s "$DEST/voices/$v.$ext" ]; then
      echo "Downloading voice $v.$ext..."
      if curl -fL --retry 3 -o "$DEST/voices/$v.$ext.part" "$base.$ext"; then
        mv "$DEST/voices/$v.$ext.part" "$DEST/voices/$v.$ext"
      else
        rm -f "$DEST/voices/$v.$ext.part"
        FAILED="$FAILED $v"
        break
      fi
    fi
  done
done

echo
for v in $VOICES; do
  if [ -s "$DEST/voices/$v.onnx" ] && [ -s "$DEST/voices/$v.onnx.json" ]; then
    if echo "Hello! This is the $v voice." | "$PIPER" --model "$DEST/voices/$v.onnx" \
         --output_file "$DEST/test.wav" >/dev/null 2>&1; then
      echo "  OK      $v"
    else
      echo "  BROKEN  $v (it downloaded but does not play; delete data/piper/voices/$v.* and run this again)"
    fi
  else
    echo "  MISSING $v (download failed)"
  fi
done
rm -f "$DEST/test.wav"
if [ -n "$FAILED" ]; then
  echo
  echo "Some voices did not download:$FAILED"
  echo "Check the Pi's internet connection, then retry just those with:"
  echo "  ./scripts/install_piper.sh$FAILED"
fi
echo "Choose a voice in Parent > Settings > Voice."
