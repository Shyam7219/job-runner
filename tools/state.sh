#!/bin/bash
# Outreach state on branch outreach-state: only *.enc files are ever committed (see its .gitignore).
#   state.sh load   decrypt state/**/*.enc in place
#   state.sh save   encrypt every plain file back, keep the last 40 logs, commit + push
set -e
ENC=(-aes-256-cbc -pbkdf2 -iter 200000 -pass env:STATE_KEY)
cd state
if [ "$1" = load ]; then
  find . -name '*.enc' -not -path './.git/*' | while read -r f; do
    openssl enc -d "${ENC[@]}" -in "$f" -out "${f%.enc}" && rm "$f"
  done
  mkdir -p inbox logs
  echo "state ready: $(find . -type f -not -path './.git/*' | wc -l | tr -d ' ') files"
  exit 0
fi
ls -1t logs/*.log 2>/dev/null | tail -n +41 | xargs rm -f
find . -type f -not -path './.git/*' -not -name '*.enc' -not -name '.gitignore' -not -name '.gitkeep' -not -name 'README.md' | while read -r f; do
  openssl enc "${ENC[@]}" -salt -in "$f" -out "$f.enc" && rm "$f"
done
git config user.name "runner-bot"; git config user.email "runner-bot@users.noreply.github.com"
git add -A
git diff --cached --quiet && { echo "no changes"; exit 0; }
git commit -q -m "run $(date '+%d %b %H:%M')"
for i in 1 2 3 4 5; do git pull -q --rebase origin outreach-state && git push -q origin HEAD:outreach-state && echo saved && exit 0; sleep $((i*5)); done
exit 1
