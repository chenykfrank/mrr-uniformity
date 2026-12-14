#!/bin/bash
cd "$(dirname "$0")" || exit 2
python3 -m mrr.scan --live "$@"
status=$?
read -r -p "请检查 2450 输出与激光器状态，按回车退出。" _
exit "$status"
