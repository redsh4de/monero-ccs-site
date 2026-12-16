#!/bin/sh
# Installs, upgrades or repairs both machines over SSH as root, from your own computer.
# Run it in the folder with the four /etc/ccs files and the release you checked.
set -eu

# root on either machine could use a forwarded agent or display
ssh() { command ssh -ax "$@"; }

release=$(cd "$(dirname "$0")/.." && pwd)
tag=${release##*/}
readme=$(dirname "$0")/README.md

stop() {
  echo "$1 See \"$2\" in $readme." >&2
  exit 1
}

ask() {
  while printf '%s: ' "$1" && read -r answer; do
    answer=${answer:-${4-}}
    case $answer in
      '' | *[!$2]*) echo "That is not $3." ;;
      *) return ;;
    esac
  done
  exit 1
}

check() {
  found=$(ssh -n -o BatchMode=yes "root@$2" '. /etc/os-release &&
    echo "$ID$VERSION_ID $(readlink /usr/local/lib/ccs/current)"') ||
    stop "Cannot log in to $2 as root." "Set up"
  os=${found%% *} current=${found#* }
  [ "$os" = debian13 ] || stop "$2 runs $os, not Debian 13." "Set up"
  version=${current##*/} state=new
  if [ -n "$version" ]; then
    [ "$version" -le "${tag#site-v}" ] ||
      stop "$2 runs site-v$version, newer than $tag." "Check the release"
    state="runs site-v$version"
  fi
  printf '%-11s %-15s %s\n' "$1" "$2" "$state"
}

install_backend() {
  echo "[$step/3] Installing the backend"
  ssh -n "root@$web" cat /etc/ssh/ssh_host_ed25519_key.pub |
    ssh "root@$backend" "$tag/deploy/install.py" backend "$tag" "$web" "$ccs_back" \
      '"$(cat)"'
}

install_web() {
  echo "[$step/3] Installing the web server"
  ssh -n "root@$backend" cat /etc/ccs/push_key.pub |
    ssh "root@$web" "$tag/deploy/install.py" web "$tag" "$backend" '"$(cat)"'
}

case ${tag#site-v} in
  '' | "$tag" | 0* | *[!0-9]*)
    stop "Unpack the release into a folder named site-vN." "Check the release"
    ;;
esac
set -- release-signers.gpg address-signers.gpg addresses.txt addresses.txt.asc
for file; do
  [ -f "$file" ] || stop "Missing $file here." "Check the release"
done

ask "Web server's address (IP or name)" 'A-Za-z0-9.:-' 'an address'
web=$answer
ask "Backend's IP address, as the web server sees it" '0-9A-Fa-f.:' 'an IP address'
backend=$answer
ccs_back=/var/www/ccs-back/storage/app
ask "ccs-back's storage folder [$ccs_back]" 'A-Za-z0-9._/-' 'a folder' "$ccs_back"
ccs_back=/${answer#/}
ask "Install Debian's security fixes every day? (y/n) [n]" yn 'y or n' n
security=
[ "$answer" != y ] || security=unattended-upgrades
ask "Install new site releases by themselves? (y/n) [n]" yn 'y or n' n
hold="touch /etc/ccs/hold"
[ "$answer" != y ] || hold="rm -f /etc/ccs/hold"

echo "Checking both machines..."
check "web server" "$web"
check backend "$backend"
printf 'Type yes to install %s as root on both: ' "$tag"
read -r answer && [ "$answer" = yes ] || exit 1
trap '[ $? = 0 ] || echo "Stopped at [$step/3]. See \"Install\" in $readme." >&2' EXIT

step=1
echo "[1/3] Copying $tag to both machines"
for host in "$web" "$backend"; do
  # installing systemd-timesyncd would remove another time service, such as chrony
  ssh -n "root@$host" "export DEBIAN_FRONTEND=noninteractive && apt-get update -qq &&
    apt-get -o DPkg::Lock::Timeout=300 install -qq $security \$(
      dpkg-query -Wf '\${db:Status-Status} \${Provides}\n' |
        grep -q '^installed .*time-daemon' || echo systemd-timesyncd) >/dev/null"
  tar -chf - "$@" | ssh "root@$host" install -d /etc/ccs '&&' \
    tar -xf - --no-same-owner --skip-old-files -C /etc/ccs '&&' "$hold"
  tar -cf - -C "$release" . |
    ssh "root@$host" install -d "$tag" '&&' tar -xf - --no-same-owner -C "$tag"
done

first=backend second=web
if ssh -n "root@$backend" test -e /etc/ccs/push_key.pub; then
  first=web second=backend
fi
step=2
"install_$first"
step=3
"install_$second"
