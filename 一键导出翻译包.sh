#!/bin/sh
set -e
cd "$(dirname "$0")"

if [ ! -f mod_l10n.py ]; then
  echo "找不到 mod_l10n.py，请和本脚本放在同一目录"
  exit 1
fi
if [ ! -d mods ]; then
  echo "找不到 mods 文件夹，请把脚本放在整合包根目录"
  exit 1
fi

echo "正在扫描 mods 里可翻译的文本……"
python3 mod_l10n.py export mods -r -o 翻译包 --missing --format bundle
echo
echo "完成：翻译包/翻译包.json ，拿去网页翻译吧"
