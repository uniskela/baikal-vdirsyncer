#!/usr/bin/env bash
set -euo pipefail
umask 077
mkdir -p secrets
chmod 700 secrets
for f in icloud-password baikal-password feed-token; do
  if [[ -e secrets/$f ]]; then echo "Refusing to overwrite secrets/$f" >&2; exit 1; fi
done
read -rsp 'Apple app-specific password: ' apple; echo
read -rsp 'Password for dedicated Baikal phonebox user: ' localpw; echo
[[ -n $apple && -n $localpw ]] || { echo 'Empty password refused'; exit 1; }
printf '%s\n' "$apple" > secrets/icloud-password
printf '%s\n' "$localpw" > secrets/baikal-password
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > secrets/feed-token
unset apple localpw
chmod 600 secrets/*
