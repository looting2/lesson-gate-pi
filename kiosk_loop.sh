#!/usr/bin/env bash

URL="http://127.0.0.1:8000"

while true
do
    chromium \
        --kiosk \
        --no-first-run \
        --noerrdialogs \
        --disable-session-crashed-bubble \
        --disable-features=TranslateUI \
        --disable-pinch \
        --password-store=basic
        --overscroll-history-navigation=0 \
        "$URL"

    sleep 1
done
