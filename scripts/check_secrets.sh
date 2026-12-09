#!/usr/bin/env bash
# Refuses secrets in files that git would publish (CLAUDE.md: "Secrets never go in committed files").
#   scripts/check_secrets.sh          check what's staged for the next commit (the pre-commit hook)
#   scripts/check_secrets.sh --all    check every committed file (CI backstop)
# Rules:
#   1. In committed env files, settings named *KEY*, *SECRET*, *TOKEN*, *PASSWORD* must be empty
#      or Floci's dummy value "test". Real values belong in .env.<env>.local (gitignored).
#   2. Files meant to stay local (.env*.local, *.secret.tfvars) must never be committed at all.
#   3. Private working notes (CLAUDE.md, PLAN.md, .claude/, docs/walkthroughs/) must never be committed.
set -u

if [ "${1:-}" = "--all" ]; then
  files=$(git ls-files)
  read_file() { cat -- "$1"; }
else
  files=$(git diff --cached --name-only --diff-filter=ACMR)
  read_file() { git show ":$1"; }   # the staged version, not what's on disk
fi

bad=0
while IFS= read -r f; do
  [ -n "$f" ] || continue
  case "$f" in
    CLAUDE.md|PLAN.md|.claude/*|docs/walkthroughs/*)
      echo "✗ $f: private working notes stay off GitHub (git rm --cached '$f')"
      bad=1
      continue ;;
  esac
  base=$(basename -- "$f")
  case "$base" in
    .env*.local|*.secret.tfvars)
      echo "✗ $f: this file is for local secrets and must not be committed (git rm --cached '$f')"
      bad=1
      continue ;;
    .env|.env.*) ;;
    *) continue ;;
  esac
  # Print "line: NAME" for every secret-like setting with a real value (never the value itself).
  hits=$(read_file "$f" | awk '
    /^[[:space:]]*#/ { next }
    match($0, /^[A-Za-z_][A-Za-z0-9_]*=/) {
      name = substr($0, 1, RLENGTH - 1)
      val = substr($0, RLENGTH + 1)
      sub(/[[:space:]]+#.*$/, "", val); gsub(/^[[:space:]]+|[[:space:]]+$/, "", val); gsub(/^["\x27]|["\x27]$/, "", val)
      if (toupper(name) ~ /(KEY|SECRET|TOKEN|PASSWORD)/ && val != "" && val != "test")
        print NR ": " name
    }')
  if [ -n "$hits" ]; then
    while IFS= read -r h; do
      echo "✗ $f line $h has a real value. Move it to the gitignored .env.<env>.local file."
    done <<< "$hits"
    bad=1
  fi
done <<< "$files"

if [ "$bad" -ne 0 ]; then
  echo "Commit refused: secrets or private files found (values not shown). Fix the lines above, then commit again."
  exit 1
fi
