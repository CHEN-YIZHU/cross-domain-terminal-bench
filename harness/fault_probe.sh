#!/bin/bash
set -eu
root="$PWD/vendor/oci/root"
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
mkdir -p "$temp/tests" "$temp/logs"
cp tasks/notebook-rebase/tests/test.sh "$temp/tests"
echo 'raise SystemExit(3)' > "$temp/tests/judge.py"
set +e
unshare -Urn -- bwrap --unshare-pid --unshare-ipc --unshare-uts --new-session --clearenv --dev /dev --proc /proc --ro-bind "$root/usr" /usr --ro-bind "$root/etc" /etc --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 --bind "$temp/logs" /logs --ro-bind "$temp/tests" /tests --setenv PATH /usr/local/bin:/usr/bin:/bin -- /bin/bash /tests/test.sh
echo "test_exit=$?"
if [[ -e "$temp/logs/verifier/reward.txt" ]]; then echo "reward=$(cat "$temp/logs/verifier/reward.txt")"; else echo "reward=absent"; fi
