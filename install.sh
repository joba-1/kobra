#!/bin/bash
# install.sh - run kobra-logger, kobra-ha and kobra-bridge as system services
# under their own user, instead of user services from ~/bin. Idempotent.
#
#   sudo ./install.sh              install / update, restart the services
#   sudo ./install.sh --uninstall  stop and remove the units (data stays)
#
# Layout (FHS):
#   /usr/local/lib/kobra/bin  kobra, kobra-logger, kobra-ha, kobra-mail-shots,
#                             send-mail.py + kobra-mail (the services' mailer)
#   /etc/kobra                credentials (conn.json, client.*), env, mail.env;
#                             root:kobra 0640, copied once from the installing
#                             user's ~/.config/kobra (kobra-setup writes there)
#   /run/kobra                last_seen.json, rewritten every 2 s - tmpfs,
#                             recreated at boot by /etc/tmpfiles.d/kobra.conf
#   /var/log/kobra            events.jsonl, mail-shots.log, watch-*.log
#   /var/lib/kobra            HOME of the user kobra; snapshots/ of the mails
#
# The installing user (sudo's caller) joins group kobra and gets ACLs, so the
# command-line tools (kobra status, kobra-watch.py, ...) find the credentials,
# the cache and the logs at once - they look there whenever the directories
# exist (KOBRA_CONF_DIR / KOBRA_RUN_DIR / KOBRA_LOG_DIR override).
set -euo pipefail

PREFIX=/usr/local/lib/kobra
ETC=/etc/kobra
USER_NAME=kobra
UNITS=(kobra-logger kobra-ha kobra-bridge)
SRC=$(cd "$(dirname "$0")" && pwd)
OWNER=${SUDO_USER:-}
OWNER_HOME=$([ -n "$OWNER" ] && getent passwd "$OWNER" | cut -d: -f6 || true)

[ "$(id -u)" = 0 ] || { echo "run as root (sudo $0)" >&2; exit 1; }

user_units() {  # $@ = systemctl --user arguments for the installing user
    [ -n "$OWNER" ] || return 0
    local uid; uid=$(id -u "$OWNER")
    sudo -u "$OWNER" XDG_RUNTIME_DIR=/run/user/$uid systemctl --user "$@" 2>/dev/null || true
}

if [ "${1:-}" = "--uninstall" ]; then
    for u in "${UNITS[@]}"; do systemctl disable --now "$u.service" 2>/dev/null || true; done
    for u in "${UNITS[@]}"; do rm -f "/etc/systemd/system/$u.service"; done
    systemctl daemon-reload
    echo "kobra services removed ($PREFIX, $ETC, /var/log/kobra, /var/lib/kobra left in place)"
    exit 0
fi

for cmd in socat ffmpeg mosquitto_pub mosquitto_sub setfacl; do
    command -v "$cmd" >/dev/null || { echo "missing: $cmd" >&2; exit 1; }
done

getent group "$USER_NAME" >/dev/null || groupadd --system "$USER_NAME"
getent passwd "$USER_NAME" >/dev/null ||
    useradd --system --gid "$USER_NAME" --home-dir /var/lib/kobra --shell /sbin/nologin "$USER_NAME"
[ -n "$OWNER" ] && usermod -aG "$USER_NAME" "$OWNER"

# --- code ---------------------------------------------------------------------
install -d -m 755 "$PREFIX/bin"
for f in kobra kobra-logger kobra-ha kobra-mail-shots; do
    install -m 755 "$SRC/$f" "$PREFIX/bin/$f"
done
MAILER_SRC=${KOBRA_MAILER_SRC:-$OWNER_HOME/bin/send-mail.py}
[ -f "$MAILER_SRC" ] && install -m 755 "$MAILER_SRC" "$PREFIX/bin/send-mail.py"
cat > "$PREFIX/bin/kobra-mail" <<EOF
#!/bin/sh
# The services' mailer: send-mail.py with the settings in $ETC/mail.env.
exec $PREFIX/bin/send-mail.py --config $ETC/mail.env "\$@"
EOF
chmod 755 "$PREFIX/bin/kobra-mail"
# SELinux: as lib_t the scripts would run as init_t; bin_t like any program.
if command -v semanage >/dev/null && command -v restorecon >/dev/null; then
    spec="${PREFIX/#\/usr\/local/\/usr}/bin(/.*)?"
    semanage fcontext -l | grep -qF "$spec " || semanage fcontext -a -t bin_t "$spec"
    restorecon -RF "$PREFIX/bin"
fi

# --- configuration (credentials copied once) -----------------------------------
install -d -m 750 -o root -g "$USER_NAME" "$ETC"
UCFG=$OWNER_HOME/.config/kobra
for f in conn.json client.crt client.key client-combined.pem; do
    if [ ! -f "$ETC/$f" ]; then
        [ -f "$UCFG/$f" ] || { echo "no $f in $ETC or $UCFG (run kobra-setup first)" >&2; exit 1; }
        install -m 640 -o root -g "$USER_NAME" "$UCFG/$f" "$ETC/$f"
    fi
done
if [ ! -f "$ETC/mail.env" ] && [ -f "$OWNER_HOME/.config/sendmail-gmail.env" ]; then
    if grep -q '^SMTP_PASS=.\+' "$OWNER_HOME/.config/sendmail-gmail.env"; then
        echo "note: $OWNER_HOME/.config/sendmail-gmail.env holds a password - not copied;" \
             "write $ETC/mail.env yourself (SMTP_HOST/PORT, MAIL_FROM, MAIL_TO)" >&2
    else
        install -m 640 -o root -g "$USER_NAME" "$OWNER_HOME/.config/sendmail-gmail.env" "$ETC/mail.env"
    fi
fi
PRINTER=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['ip'])" "$ETC/conn.json")
cat > "$ETC/env" <<EOF
# kobra services (written by install.sh)
KOBRA_CONF_DIR=$ETC
KOBRA_RUN_DIR=/run/kobra
KOBRA_LOG_DIR=/var/log/kobra
KOBRA_SNAPSHOT_DIR=/var/lib/kobra/snapshots
KOBRA_MAILER=$PREFIX/bin/kobra-mail
KOBRA_PRINTER=$PRINTER
HOME=/var/lib/kobra
PATH=$PREFIX/bin:/usr/bin:/bin
EOF
chmod 640 "$ETC/env"; chown root:"$USER_NAME" "$ETC/env"

# --- data directories (cache in memory, logs, home) ---------------------------
{
    echo "# kobra (written by install.sh): runtime cache in memory, logs, home"
    echo "d /run/kobra     2770 kobra kobra -"
    echo "d /var/log/kobra 2770 kobra kobra -"
    echo "d /var/lib/kobra 0750 kobra kobra -"
    echo "d /var/lib/kobra/snapshots 2770 kobra kobra -"
    if [ -n "$OWNER" ]; then
        for d in /run/kobra /var/log/kobra /var/lib/kobra/snapshots; do
            echo "a+ $d - - - - u:$OWNER:rwx,d:u:$OWNER:rwx,d:g:kobra:rwx"
        done
        echo "a+ /var/lib/kobra - - - - u:$OWNER:rx"
    fi
} > /etc/tmpfiles.d/kobra.conf
systemd-tmpfiles --create /etc/tmpfiles.d/kobra.conf
[ -n "$OWNER" ] && setfacl -R -m "u:$OWNER:rX" "$ETC"

# --- move the user-service data over (once) ------------------------------------
if [ -f "$UCFG/events.jsonl" ] && [ ! -f /var/log/kobra/events.jsonl ]; then
    install -m 660 -o kobra -g kobra "$UCFG/events.jsonl" /var/log/kobra/events.jsonl
    for f in "$UCFG"/mail-shots.log "$UCFG"/watch-*.log; do
        [ -f "$f" ] && install -m 660 -o kobra -g kobra "$f" /var/log/kobra/
    done
    echo "copied events.jsonl and the logs from $UCFG to /var/log/kobra"
fi
# files that were already there (or copied) get the owner's ACL too; the
# directory's default ACL only covers new ones
[ -n "$OWNER" ] && setfacl -R -m "u:$OWNER:rwX" /run/kobra /var/log/kobra /var/lib/kobra/snapshots

# --- units: the user services go, the system services come ---------------------
user_units disable --now "${UNITS[@]/%/.service}"
user_units reset-failed "${UNITS[@]/%/.service}"
for u in "${UNITS[@]}"; do
    install -m 644 "$SRC/systemd/system/$u.service" "/etc/systemd/system/$u.service"
done
systemctl daemon-reload
for u in "${UNITS[@]}"; do systemctl enable "$u.service" >/dev/null 2>&1; systemctl restart "$u.service"; done
sleep 3
systemctl is-active "${UNITS[@]/%/.service}" | paste -sd' '
echo "kobra services installed (logs: journalctl -u kobra-logger -u kobra-ha -u kobra-bridge)"
