#!/bin/bash
# 把小镇打包成双击就能用的 app，默认放到桌面：
#   bash town/launcher/build_app.sh            生成 ~/Desktop/AI小镇.app
#   bash town/launcher/build_app.sh 目标目录   生成 目标目录/AI小镇.app
# 换了 python3 或 claude 的安装位置、挪了 Auto-Agent 目录之后，重跑一次就行。
# 图标用 town/launcher/AppIcon.icns（改了设计先跑 make_icon.py）。
# 只替换自己打包出来的旧 AI小镇.app（认 bundle id），同名的别的东西不碰；正在运行时不替换。
set -euo pipefail

HERE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"
NAME="AI小镇"
BUNDLE_ID="com.autoagent.town"
DEST_DIR="${1:-$HOME/Desktop}"

PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "找不到 python3" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 9))' ||
  { echo "python3 太旧，要 3.9 以上（小镇服务器用到 zoneinfo）：$PY" >&2; exit 1; }
command -v claude >/dev/null || echo "提醒：PATH 里没有 claude，对话亭会用不了" >&2
[ -d "$DEST_DIR" ] || { echo "目标目录不存在：$DEST_DIR" >&2; exit 1; }
DEST_DIR="$(CDPATH= cd -- "$DEST_DIR" && pwd -P)"
APP="$DEST_DIR/$NAME.app"

if [ -e "$APP" ]; then
  old_id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist" 2>/dev/null || true)"
  if [ "$old_id" != "$BUNDLE_ID" ]; then
    echo "$APP 已经存在，但不是这个脚本打包的（bundle id：${old_id:-没有}），不覆盖" >&2
    exit 1
  fi
  running="$(ps -axww -o command=)"
  if [[ "$running" == *"$APP/Contents/MacOS/"* ]]; then
    echo "$NAME 正在运行，先在程序坞里退出它再打包" >&2
    exit 1
  fi
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
BUILD="$TMP/$NAME.app"
osacompile -s -o "$BUILD" "$HERE/app.applescript"  # -s：常驻程序坞，退出时才停服务器

RES="$BUILD/Contents/Resources"
PLIST="$BUILD/Contents/Info.plist"
rm -f "$RES/applet.icns" "$RES/Assets.car"
cp "$HERE/AppIcon.icns" "$RES/AppIcon.icns"
pb() { /usr/libexec/PlistBuddy -c "$1" "$PLIST"; }
pb "Delete :CFBundleIconName" 2>/dev/null || true
for kv in "CFBundleIconFile=AppIcon" "CFBundleIdentifier=$BUNDLE_ID" "CFBundleName=$NAME" \
          "CFBundleDisplayName=$NAME" "CFBundleShortVersionString=1.0"; do
  pb "Delete :${kv%%=*}" 2>/dev/null || true
  pb "Add :${kv%%=*} string ${kv#*=}"
done

# 入口脚本：从访达打开的 app 只有系统默认的 PATH，换成现在终端里的，小镇服务器才找得到 claude 和 ssh
APP_PATH="$(printf '%s\n' "$PATH" | tr ':' '\n' | awk 'NF && !seen[$0]++' |
  while IFS= read -r dir; do if [ -d "$dir" ]; then printf '%s:' "$dir"; fi; done)"
APP_PATH="${APP_PATH%:}"
{
  echo '#!/bin/bash'
  echo "# AI小镇.app 的入口，由 town/launcher/build_app.sh 在 $(date '+%Y-%m-%d %H:%M') 生成，重新打包会覆盖。"
  echo '# 从访达打开的 app 只有系统默认的 PATH，这里换成打包时终端里的 PATH，小镇服务器才找得到 claude 和 ssh。'
  printf 'export PATH=%q\n' "$APP_PATH"
  printf 'export LANG="${LANG:-%s}"\n' "${LANG:-en_US.UTF-8}"
  printf 'PY=%q\n' "$PY"
  echo '[ -x "$PY" ] || PY="$(command -v python3)"'
  printf 'exec "$PY" %q "$@"\n' "$HERE/launcher.py"
} > "$RES/town-launcher"
chmod 755 "$RES/town-launcher"

xattr -cr "$BUILD"
codesign --force --deep --sign - "$BUILD"
codesign --verify --deep --strict "$BUILD"

rm -rf "$APP"
mv "$BUILD" "$APP"
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
[ -x "$LSREGISTER" ] && "$LSREGISTER" -f "$APP" || true
touch "$APP"
echo "已生成：$APP"
