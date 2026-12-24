#!/usr/bin/env bash
# Reproduce a V2 submission in a separate namespace, without executing it on the host.
set -euo pipefail
candidate=$(realpath "$2")
cd "$(dirname "$0")/.."
case "$1" in
  notebook-rebase) name=inkbook ;;
  settlement-desk) name=desk ;;
  *) exit 2 ;;
esac
test_script=diagnose
if [[ ${3:-} == --holdout ]]; then test_script=holdout; fi
root=$(realpath vendor/oci/root)
task=$PWD/tasks/$1
test -d "$candidate/$name" && test ! -L "$candidate/$name" || exit 2
exec unshare -Urn -- bwrap --unshare-pid --unshare-ipc --unshare-uts --die-with-parent \
    --new-session --clearenv --dev /dev --proc /proc --ro-bind "$root/usr" /usr \
    --ro-bind "$root/etc" /etc --symlink usr/bin /bin --symlink usr/lib /lib \
    --symlink usr/lib64 /lib64 --ro-bind "$task/tests" /tests \
    --ro-bind "$task/environment/app" /app --ro-bind "$candidate/$name" "/app/$name" \
    --ro-bind "$PWD/harness/$test_script.py" /diagnose.py \
    --ro-bind "$PWD/harness/s1_scorecard.json" /groups.json \
    --setenv LANG C.UTF-8 --setenv PATH /usr/local/bin:/usr/bin:/bin --chdir /app \
    -- python3 -ISB /diagnose.py
