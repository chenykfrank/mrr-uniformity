#!/bin/bash
cd "$(dirname "$0")" || exit 2
echo '微环测试台连接检查 | 仅查询 *IDN?'
if python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    python3 -m mrr
    result=$?
else
    echo '需要 Python 3.11 或更新版本，请在终端检查 python3 --version。'
    result=2
fi
read -r -p '按回车关闭…' _
exit "$result"
