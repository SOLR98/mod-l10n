#!/bin/sh
set -e
cd "$(dirname "$0")"

if [ ! -f 翻译包/翻译包.json ]; then
  echo "没找到 翻译包/翻译包.json ，请先导出一份"
  exit 1
fi

echo "先预演，不改任何文件……"
python3 mod_l10n.py import 翻译包/翻译包.json -o mods --dry-run
printf "确认写入？会自动备份 .bak（y/N）: "
read -r ans
[ "$ans" = "y" ] || [ "$ans" = "Y" ] || { echo "已取消"; exit 0; }

python3 mod_l10n.py import 翻译包/翻译包.json -o mods -y
echo
echo "完成，重启游戏即可看到中文"
