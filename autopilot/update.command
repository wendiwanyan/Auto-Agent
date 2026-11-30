#!/bin/bash
# 双击这个文件：在终端里应用最新的那个还没应用的更新包（要你输入包名确认）。也可以直接运行 python3 autopilot/update.py apply。
cd "$(dirname "$0")/.." || exit 1
python3 autopilot/update.py apply
echo
read -n 1 -s -r -p "按任意键关闭这个窗口"
echo
