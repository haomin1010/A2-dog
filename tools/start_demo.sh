#!/usr/bin/env bash
# 默认唤醒词由 brain.main 提供。
cd "$(dirname "$0")/.."
if [[ -n "$A2_WAKE_WORDS" ]]; then
    set -- --wake-words "$A2_WAKE_WORDS" "$@"
fi
exec bash tools/start_brain_screen.sh --wake "$@"
