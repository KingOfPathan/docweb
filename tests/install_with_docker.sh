#!/bin/bash
# Installs the unedited deploy/install.yaml with Docker on a throwaway machine. Two pools are made in memory under /mnt.
# Never run this on a NAS.
set -euo pipefail
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "Only for the automatic test run"; exit 1; }
cd "$(dirname "$0")/.."
work=$(mktemp -d)
docker build -q -t docweb-install-test:1 . >/dev/null
sed 's#^x-image:.*#x-image: \&image docweb-install-test:1#' deploy/install.yaml > "$work/install.yaml"
mkdir -p /mnt/tank /mnt/.ix-apps
mount -t tmpfs tank /mnt/tank
mount -t tmpfs apps /mnt/.ix-apps
echo secret > /mnt/.ix-apps/other-app
mkdir /mnt/tank/Contracts
echo "Lift inspection contract" > /mnt/tank/Contracts/lift.txt
app() { docker compose -p ix-docweb -f "$work/install.yaml" "$@"; }
page() { curl -sk -b "$work/cookies" -c "$work/cookies" "$@"; }
trap 'app logs --no-color | tail -40' ERR
until_true() { for _ in $(seq 60); do if "$@"; then return 0; fi; sleep 1; done; echo "Timed out: $*"; return 1; }
unlock() {      # number of starts of the web part so far, each makes a new code
  rm -f "$work/cookies"
  until_true sh -c "[ \$(docker logs docweb-web 2>&1 | grep -c 'type this code') -ge $1 ]"
  code=$(docker logs docweb-web 2>&1 | sed -n 's/.*type this code: //p' | tail -1)
  until_true sh -c "curl -sk https://127.0.0.1:8095/healthz | grep -q setup"
  page -o /dev/null --data-urlencode "code=$code" https://127.0.0.1:8095/setup/code
  page https://127.0.0.1:8095/setup > "$work/form"
  token=$(sed -n "s/.*name='token' value='\([^']*\)'.*/\1/p" "$work/form" | head -1)
  [ -n "$token" ]
}
signs_in() { [ "$(page -o /dev/null -w '%{http_code} %{redirect_url}' --data-urlencode username=tester --data-urlencode "password=$pw" https://127.0.0.1:8095/login)" = "303 https://127.0.0.1:8095/" ]; }
pw="test-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"

app up -d
unlock 1
# every app that starts gets mounts below .ix-apps. They stay hidden and do not disturb DocWeb
mkdir /mnt/.ix-apps/docker
mount -t tmpfs other /mnt/.ix-apps/docker
sleep 3
[ "$(docker inspect -f '{{.RestartCount}}' docweb-web)" = 0 ]
# what the two parts can see and write
for part in docweb-worker docweb-web; do
  seen=$(docker exec $part ls -A /host/.ix-apps)
  [ -z "$seen" ]
  docker exec $part ls /host/tank/Contracts/lift.txt >/dev/null
done
read_only() { docker exec docweb-web ls "$1" >/dev/null || return 1; if docker exec docweb-web touch "$1/web-was-here" 2>/dev/null; then echo "The web page can write to $1"; return 1; fi; }
read_only /host/tank
# a pool that is mounted later is seen. It comes in writable, so the web part starts again and has it read only
mkdir /mnt/fast && mount -t tmpfs fast /mnt/fast && mkdir /mnt/fast/Lifts
unlock 2
page "https://127.0.0.1:8095/setup/folders?at=/mnt/fast" | grep -q Lifts
read_only /host/fast
page -o "$work/answer" --data-urlencode "token=$token" -d shares=/mnt/tank -d state=/mnt/fast/docweb -d library=/mnt/tank/TextLibrary \
  -d address=192.168.1.50 -d timezone=Europe/London -d username=tester --data-urlencode "password=$pw" --data-urlencode "again=$pw" https://127.0.0.1:8095/setup
until_true signs_in
[ -f /mnt/fast/docweb/config/ftc.yaml ]
[ -f /mnt/fast/docweb/control/control.db ]
app restart
until_true signs_in

# Delete in TrueNAS is "down" with the volumes. Then the same file again
app down --remove-orphans -v
[ -f /mnt/fast/docweb/control/control.db ]
[ -f /mnt/tank/Contracts/lift.txt ]
app up -d
unlock 1
grep -q "DocWeb was here before" "$work/form"
page -o "$work/answer" --data-urlencode "token=$token" -d use=/mnt/fast/docweb -d shares=/mnt/tank -d library=/mnt/tank/TextLibrary https://127.0.0.1:8095/setup
until_true signs_in

# the pool with the settings is away at a start: wait, make nothing, go on when it is back
app stop
mkdir "$work/away"; cp -a /mnt/fast/. "$work/away/"; umount /mnt/fast
app start
until_true sh -c "curl -sk https://127.0.0.1:8095/ | grep -q 'Waiting for the settings folder'"
[ -z "$(ls -A /mnt/fast)" ]
mount -t tmpfs fast /mnt/fast; cp -a "$work/away/." /mnt/fast/
until_true signs_in
sleep 3
until_true signs_in
read_only /host/fast
read_only /host/tank
app down -v
umount /mnt/fast /mnt/tank
echo "Installed, set up, restarted, deleted and reinstalled without an edit."
