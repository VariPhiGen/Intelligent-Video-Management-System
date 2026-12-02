#!/usr/bin/env bash
# pick-subnet.sh — print a free /24 for the E2E network, inside 172.16.0.0/12.
#
# WHY INSIDE 172.16.0.0/12. deploy/mediamtx.yml grants the relay's control API
# (and publish/read) to 127.0.0.1/8, ::1 and 172.16.0.0/12, the range Docker
# normally allocates bridge networks from. The E2E stack runs the PRODUCT's
# relay config, unedited, so its network has to sit inside that grant. On a
# busy host Docker's own pool runs out: one host had every 172.17–172.31 /16
# taken, Docker handed E2E 192.168.64.0/20, and MediaMTX refused the api's
# calls, which is a failure nothing in the test could explain.
#
# Widening the grant instead was rejected. That file ships, and on a Docker
# Desktop install it would give full relay access to every private LAN.
#
# Usage:  <in-use CIDRs, one per line> | pick-subnet.sh
#   in-use = every IPv4 subnet of every Docker network, plus host routes.
# Prints the first /24 that overlaps none of them, starting from the top of
# 172.31 and working down (the top is where Docker's pool reaches last).
# Exits 1, with a message, when every /24 in 172.16.0.0/12 is taken.
set -euo pipefail

ip2int() {
  local IFS=. a b c d
  read -r a b c d <<<"$1"
  echo $(( (a << 24) | (b << 16) | (c << 8) | d ))
}

used_net=()
used_mask=()
while IFS= read -r cidr; do
  cidr="${cidr// /}"
  [[ "$cidr" =~ ^([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)/([0-9]+)$ ]] || continue
  bits="${BASH_REMATCH[2]}"
  mask=$(( bits == 0 ? 0 : (0xFFFFFFFF << (32 - bits)) & 0xFFFFFFFF ))
  used_net+=( $(( $(ip2int "${BASH_REMATCH[1]}") & mask )) )
  used_mask+=( "$mask" )
done

m24=$(( 0xFFFFFF00 ))
for b in $(seq 31 -1 16); do
  for c in $(seq 255 -1 0); do
    cand=$(( (172 << 24) | (b << 16) | (c << 8) ))
    clash=0
    for i in "${!used_net[@]}"; do
      # Two networks overlap when they agree under the SHORTER prefix's mask.
      m=$(( used_mask[i] & m24 ))
      if [ $(( cand & m )) -eq $(( used_net[i] & m )) ]; then clash=1; break; fi
    done
    if [ "$clash" = 0 ]; then echo "172.${b}.${c}.0/24"; exit 0; fi
  done
done

echo "no free /24 left in 172.16.0.0/12 on this host; set E2E_SUBNET to one that is free" >&2
exit 1
