FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    ALLY_SIM_PROFILE=fresh_rc72la \
    ALLY_SIM_USER=player \
    ALLY_SIM_STATE=/sim_state/state.json \
    ALLY_SIM_DRIVES=/sim_drives

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        openssh-server \
        python3 \
        ca-certificates && \
    rm -rf /var/lib/apt/lists/* && \
    useradd -m -s /bin/sh -u 1000 player && \
    passwd -d player >/dev/null 2>&1 || true && \
    mkdir -p /run/sshd /sim_state /sim_drives /usr/local/lib/ally_sim && \
    ln -sf /usr/bin/python3 /usr/local/bin/python && \
    ln -sf /usr/bin/python3 /usr/local/bin/python.exe

RUN printf '%s\n' \
    'Port 22' \
    'Protocol 2' \
    'HostKey /etc/ssh/ssh_host_ed25519_key' \
    'HostKey /etc/ssh/ssh_host_rsa_key' \
    'PubkeyAuthentication yes' \
    'AuthorizedKeysFile .ssh/authorized_keys' \
    'PasswordAuthentication no' \
    'KbdInteractiveAuthentication no' \
    'PermitEmptyPasswords no' \
    'PermitRootLogin no' \
    'PermitUserEnvironment yes' \
    'UsePAM no' \
    'Subsystem sftp /usr/lib/openssh/sftp-server' \
    > /etc/ssh/sshd_config

COPY sim_common.py sim_init.py cli_shims.py powershell_shim.py /usr/local/lib/ally_sim/
COPY sitecustomize.py /tmp/sitecustomize.py
COPY entrypoint.sh /usr/local/bin/entrypoint.sh

RUN STDLIB="$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')" && \
    rm -f "$STDLIB/sitecustomize.py" && \
    mv /tmp/sitecustomize.py "$STDLIB/sitecustomize.py" && \
    chmod 0644 "$STDLIB/sitecustomize.py" /usr/local/lib/ally_sim/sim_common.py && \
    chmod 0755 \
        /usr/local/bin/entrypoint.sh \
        /usr/local/lib/ally_sim/sim_init.py \
        /usr/local/lib/ally_sim/cli_shims.py \
        /usr/local/lib/ally_sim/powershell_shim.py && \
    ln -sf /usr/local/lib/ally_sim/powershell_shim.py /usr/local/bin/powershell && \
    ln -sf /usr/local/lib/ally_sim/powershell_shim.py /usr/local/bin/powershell.exe && \
    for tool in powercfg robocopy icacls cmd py winget sc netsh tasklist where; do \
        ln -sf /usr/local/lib/ally_sim/cli_shims.py "/usr/local/bin/${tool}" && \
        ln -sf /usr/local/lib/ally_sim/cli_shims.py "/usr/local/bin/${tool}.exe"; \
    done && \
    ssh-keygen -A

EXPOSE 22

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
