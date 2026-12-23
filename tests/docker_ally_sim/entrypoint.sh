#!/bin/sh
set -eu

mkdir -p /run/sshd /sim_state /sim_drives

if [ ! -f /etc/ssh/ssh_host_ed25519_key ]; then
    ssh-keygen -A >/dev/null 2>&1
fi

ALLY_SIM_NATIVE_PY=1 /usr/bin/python3 -S /usr/local/lib/ally_sim/sim_init.py

exec /usr/sbin/sshd -D -e
