#!/bin/sh
set -e
cd "$(dirname "$0")"
python3 mod_l10n.py autoapply --dry-run
printf "确认写入 mods 里的 jar？（y/N） "
read -r ans
[ "$ans" = "y" ] || [ "$ans" = "Y" ] || { echo "已取消"; exit 0; }
python3 mod_l10n.py autoapply
