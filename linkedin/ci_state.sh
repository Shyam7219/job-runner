#!/bin/bash
# Persist linkedin/state/ (drafts, logs, Telegram offset) on the 'linkedin-state' branch between GitHub Actions runs.
# Usage: ci_state.sh load | save      (never stores the LinkedIn token — that lives in a GitHub secret)
# With STATE_KEY set (public runner repo) the state is kept only as one AES-256 encrypted file: state.tar.gz.enc
set -e
ST="$RUNNER_TEMP/state-branch"
URL="https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
ENC=(-aes-256-cbc -pbkdf2 -iter 200000 -pass env:STATE_KEY)
cd "$GITHUB_WORKSPACE"
if [ "$1" = load ]; then
  mkdir -p linkedin/state
  if git clone -q --depth 1 --branch linkedin-state "$URL" "$ST" 2>/dev/null; then
    if [ -f "$ST/state.tar.gz.enc" ]; then
      openssl enc -d "${ENC[@]}" -in "$ST/state.tar.gz.enc" | tar -xz -C linkedin/state
    else
      cp -R "$ST"/state/. linkedin/state/ 2>/dev/null || true
    fi
    echo "state loaded: $(ls linkedin/state | wc -l | tr -d ' ') files"
  else
    mkdir -p "$ST" && cd "$ST" && git init -q && git checkout -q -b linkedin-state && git remote add origin "$URL"
    echo "no state branch yet — starting fresh"
  fi
else
  cd "$ST"
  if [ -n "$STATE_KEY" ]; then
    git rm -rq --ignore-unmatch state >/dev/null
    tar -cz -C "$GITHUB_WORKSPACE/linkedin/state" --exclude '*.log' --exclude 'li_token.json' . | openssl enc "${ENC[@]}" -salt -out state.tar.gz.enc
    printf '*\n!.gitignore\n!*.enc\n' > .gitignore
  else
    mkdir -p state && rsync -a --delete --exclude '*.log' --exclude 'li_token.json' "$GITHUB_WORKSPACE/linkedin/state/" state/
  fi
  git add -A
  git -c user.name="linkedin-bot" -c user.email="actions@users.noreply.github.com" commit -qm "state $(date -u +%FT%TZ)" || { echo "no state change"; exit 0; }
  git push -q origin linkedin-state && echo "state saved"
fi
