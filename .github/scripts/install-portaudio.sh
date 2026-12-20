#!/usr/bin/env bash
set -e

dpkg -s libportaudio2 >/dev/null 2>&1 && exit 0
sudo systemctl stop apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service unattended-upgrades.service 2>/dev/null || true
APT_DIR="$(mktemp -d)"
chmod 755 "$APT_DIR"
APT_LIST="$APT_DIR/sources.list"
APT_PARTS="$APT_DIR/sources.list.d"
mkdir -p "$APT_PARTS"
APT_OPTS=(
  -o Acquire::Retries=1
  -o Acquire::http::Timeout=10
  -o Acquire::https::Timeout=10
  -o Acquire::ForceIPv4=true
  -o Acquire::Languages=none
  -o APT::Get::List-Cleanup=0
  -o DPkg::Lock::Timeout=25
  -o "Dir::Etc::sourcelist=$APT_LIST"
  -o "Dir::Etc::sourceparts=$APT_PARTS"
)
for try in 1 2 3; do
  APT_LISTS="$APT_DIR/lists-$try"
  mkdir -p "$APT_LISTS/partial"
  TRY_OPTS=("${APT_OPTS[@]}" -o "Dir::State::Lists=$APT_LISTS")
  case "$try" in
    1) MIRROR="https://mirrors.edge.kernel.org/ubuntu" ;;
    2) MIRROR="http://azure.archive.ubuntu.com/ubuntu" ;;
    3) MIRROR="http://archive.ubuntu.com/ubuntu" ;;
  esac
  printf 'deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s noble main universe\ndeb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] %s noble-updates main universe\n' "$MIRROR" "$MIRROR" > "$APT_LIST"
  if sudo timeout 90 apt-get "${TRY_OPTS[@]}" update -q && sudo timeout 120 apt-get "${TRY_OPTS[@]}" install -y -q --no-install-recommends libportaudio2; then exit 0; fi
  echo "libportaudio2: попытка $try ($MIRROR) не прошла, ждём 15 с"
  sleep 15
done
exit 1
