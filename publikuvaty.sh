#!/usr/bin/env bash
# Створює ПУБЛІЧНЕ репо steptonite/tremba-klipy, вмикає Pages (джерело: Actions), робить перший запуск.
# Запускати лише після "так" власника:  TAK=1 bash publikuvaty.sh
set -euo pipefail
[ "${TAK:-}" = "1" ] || { echo "Нічого не зроблено. Потрібна згода: TAK=1 bash $0" >&2; exit 2; }
cd "$(dirname "$0")"
REPO=steptonite/tremba-klipy
BOT="github-actions[bot]"
MAIL="41898282+github-actions[bot]@users.noreply.github.com"
[ -d .git ] || git init -b main
git add .github onovyty.py stop.txt blok.txt pin.txt publikuvaty.sh
git diff --cached --quiet || git -c user.name="$BOT" -c user.email="$MAIL" commit -m "klipy: auto update" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
gh repo create "$REPO" --public --source . --remote origin --push
gh api -X POST "repos/$REPO/pages" -f build_type=workflow
sleep 10
gh workflow run onovyty.yml -R "$REPO"
echo "Перевірка: gh run watch -R $REPO ; далі https://steptonite.github.io/tremba-klipy/vid.json"
