#!/bin/sh
# Installs, upgrades or repairs both machines over SSH as root, from your own computer.
# Run it in the folder with the four /etc/ccs files and the release you checked.
set -eu

sockets=$(mktemp -d /tmp/ccs.XXXXXX)
# root on either machine could use a forwarded agent or display. One login to each
# machine serves the whole run, so a passphrase or a code is asked for once.
ssh() {
  command ssh -ax -o ControlMaster=auto -o ControlPersist=900 \
    -o "ControlPath=$sockets/%C" "$@"
}

finish() {
  [ $? = 0 ] || [ -z "${step-}" ] ||
    echo "Stopped at [$step/3]. See \"Install\" in $readme." >&2
  for socket in "$sockets"/*; do
    [ ! -S "$socket" ] ||
      command ssh -O exit -o "ControlPath=$socket" machine 2>/dev/null || true
  done
  rm -rf "$sockets"
}
trap finish EXIT
trap 'exit 130' HUP INT TERM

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
  found=$(ssh -n "root@$2" '. /etc/os-release &&
    echo "$ID$VERSION_ID $(readlink /usr/local/lib/ccs/current)"') ||
    stop "Cannot log in to $2 as root." "Set up"
  os=${found%% *} current=${found#* }
  [ "$os" = debian13 ] || stop "$2 runs $os, not Debian 13." "Set up"
  version=${current##*/} state=new
  if [ -n "$version" ]; then
    [ "$version" -le $((${tag#site-v} + 1)) ] ||
      stop "$2 runs site-v$version, newer than $tag." "Check the release"
    state="runs site-v$version"
    [ "$version" -le "${tag#site-v}" ] || state="goes back from site-v$version"
  fi
  printf '%-11s %-15s %s\n' "$1" "$2" "$state"
}

install_backend() {
  echo "[$step/3] Installing the backend"
  ssh -n "root@$web" cat /etc/ssh/ssh_host_ed25519_key.pub |
    ssh "root@$backend" "$tag/deploy/install/install.py" backend "$tag" \
      "$web" "$ccs_back" '"$(cat)"'
}

install_web() {
  echo "[$step/3] Installing the web server"
  ssh -n "root@$backend" cat /etc/ccs/push_key.pub |
    ssh "root@$web" "$tag/deploy/install/install.py" web "$tag" "$backend" '"$(cat)"'
}

case ${tag#site-v} in
  '' | "$tag" | 0* | *[!0-9]*)
    stop "Unpack the release into a folder named site-vN." "Check the release"
    ;;
esac
set -- release-signers.gpg address-signers.gpg addresses.txt addresses.txt.asc
signed="SHA256SUMS SHA256SUMS.asc ccs-$tag.tar"
for file in "$@" $signed; do
  [ -f "$file" ] || stop "Missing $file here." "Check the release"
done

ask "Web server's address (IP or name)" 'A-Za-z0-9.:-' 'an address'
web=$answer
[ "$web" != ccs.getmonero.org ] ||
  stop "Give the web server's own address: that name can lead to the old site." "Set up"
ask "Backend's IP address, as the web server sees it" '0-9A-Fa-f.:' 'an IP address'
backend=$answer
ccs_back=/var/www/ccs-back/storage/app
ask "ccs-back's storage folder [$ccs_back]" 'A-Za-z0-9._/-' 'a folder' "$ccs_back"
ccs_back=/${answer#/}
ask "Install Debian's security fixes every day? (y/n) [n]" yn 'y or n' n
security=
[ "$answer" != y ] || security=unattended-upgrades

echo "Checking both machines..."
check "web server" "$web"
check backend "$backend"
printf 'Type yes to install %s as root on both: ' "$tag"
read -r answer && [ "$answer" = yes ] || exit 1

step=1
for host in "$web" "$backend"; do
  echo "[1/3] Copying $tag to $host"
  # installing systemd-timesyncd would remove another time service, such as chrony
  # dpkg finishes what a power loss cut short, or apt refuses to run
  # apt waits for dpkg's lock itself, but not for its own two
  ssh -n "root@$host" "export DEBIAN_FRONTEND=noninteractive
    for lock in lib/apt/lists cache/apt/archives; do
      flock --fcntl -w 300 /var/\$lock/lock true
    done
    dpkg --configure -a >/dev/null; apt-get update -qq &&
    apt-get -o DPkg::Lock::Timeout=300 install -qq python3 $security \$(
      dpkg-query -Wf '\${db:Status-Status} \${Provides}\n' |
        grep -q '^installed .*time-daemon' || echo systemd-timesyncd) >/dev/null &&
    { [ -z '$security' ] ||
      printf 'APT::Periodic::%s \"1\";\n' Update-Package-Lists Unattended-Upgrade \
        >/etc/apt/apt.conf.d/20auto-upgrades; }"
  # cp runs once every file has arrived, so a cut-off copy leaves none in /etc/ccs
  # shellcheck disable=SC2086 # the tag is checked, so the names hold no space
  tar -chf - "$@" $signed -C "$release" . |
    ssh "root@$host" install -d /etc/ccs "$tag" '&&' cd "$tag" '&&' \
      tar -xf - --no-same-owner '&&' cp --update=none "$@" /etc/ccs '&&' \
      'for file in *.gpg addresses.txt*; do
        cmp -s "$file" "/etc/ccs/$file" ||
          echo "It keeps its own $file. To replace that, see \"Keys and certificates\"."
      done'
done

first=backend second=web
if ssh -n "root@$backend" test -e /etc/ccs/push_key.pub; then
  first=web second=backend
fi
step=2
"install_$first"
step=3
"install_$second"
