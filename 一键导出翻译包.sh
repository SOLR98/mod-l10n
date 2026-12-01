#!/bin/sh
set -e
cd "$(dirname "$0")"
python3 mod_l10n.py autopack
echo
echo "完成：翻译包/翻译包.json"
