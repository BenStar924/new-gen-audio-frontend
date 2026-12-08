#!/bin/sh
# Start the HUBS Audio console at power-on: the backend, then the UI fullscreen
# on the Pi's screen. Run from the unpacked package folder:
#
#     sudo ./deploy/autostart.sh install                  # start at boot
#     sudo ./deploy/autostart.sh install --demo-controls  # + /demo page on the network
#     sudo ./deploy/autostart.sh install --splash         # + boot splash screen
#     sudo ./deploy/autostart.sh install --screen 1024x600  # if the bottom is cut off
#     sudo ./deploy/autostart.sh remove                   # undo all of it
#
# The backend is the reference backend (dev-server.py), for demos on the bench
# Pi. When the real backend exists, it replaces hubs-backend.service.
#
# Getting back to a command prompt (also printed after install):
#   1. Ctrl+Alt+F2 at the Pi's keyboard gives a login prompt; Ctrl+Alt+F7 goes
#      back to the UI.
#   2. Over SSH:  kiosk stop   (UI off until the next boot; login prompt shown)
#                 kiosk off    (UI never starts at boot until `kiosk on`)
#   3. No keyboard or network: put the SD card in a computer and create an
#      empty file named  no-kiosk  on its boot partition. The UI is skipped at
#      the next boot and the screen shows the login prompt.
#
# Re-run `install` after unpacking a newer package: it replaces the installed
# copy in /opt/hubs-audio-ui.

set -eu

DEST=/opt/hubs-audio-ui
LIB=/usr/local/lib/hubs-audio-ui
UNITS=/etc/systemd/system
PKG=$(cd "$(dirname "$0")/.." && pwd)

die() { echo "autostart: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run with sudo"
ACTION=${1:-}
[ $# -gt 0 ] && shift
DEMO_CONTROLS=0
SPLASH=0
SCREEN=""
while [ $# -gt 0 ]; do
    case "$1" in
        --demo-controls) DEMO_CONTROLS=1 ;;
        --splash) SPLASH=1 ;;
        --screen)
            [ $# -gt 1 ] || die "--screen needs a size, e.g. --screen 1024x600"
            SCREEN=$2; shift
            echo "$SCREEN" | grep -Eq '^[0-9]{3,4}x[0-9]{3,4}$' || die "--screen wants WIDTHxHEIGHT, e.g. 1024x600" ;;
        *) die "unknown option $1" ;;
    esac
    shift
done

# The user the UI runs as: whoever ran sudo (hubs on the bench Pi).
RUN_USER=${SUDO_USER:-hubs}
id "$RUN_USER" >/dev/null 2>&1 || die "no user $RUN_USER"

# The boot partition: /boot/firmware on current Raspberry Pi OS, /boot before.
if [ -d /boot/firmware ]; then BOOT=/boot/firmware; else BOOT=/boot; fi

install_splash() {
    echo "  splash: installing plymouth and the HUBS Audio theme"
    apt-get install -y plymouth plymouth-themes >/dev/null
    theme=/usr/share/plymouth/themes/hubs
    mkdir -p "$theme"
    cp "$PKG/deploy/splash/logo.png" "$theme/logo.png"
    cat > "$theme/hubs.plymouth" <<EOF
[Plymouth Theme]
Name=HUBS Audio
Description=HUBS Audio boot splash
ModuleName=script

[script]
ImageDir=$theme
ScriptFile=$theme/hubs.script
EOF
    cat > "$theme/hubs.script" <<'EOF'
# Hamilton navy, with the HUBS Audio mark centred: the same look as the UI's
# own loading screen, so power-on to UI reads as one screen.
Window.SetBackgroundTopColor(0.169, 0.165, 0.369);
Window.SetBackgroundBottomColor(0.169, 0.165, 0.369);
logo.image = Image("logo.png");
logo.sprite = Sprite(logo.image);
logo.sprite.SetX(Window.GetX() + Window.GetWidth() / 2 - logo.image.GetWidth() / 2);
logo.sprite.SetY(Window.GetY() + Window.GetHeight() / 2 - logo.image.GetHeight() / 2);
EOF
    plymouth-set-default-theme hubs
    update-initramfs -u >/dev/null 2>&1 || true

    # Quiet, splashed boot: kernel text and the rainbow square hidden. Each
    # file is backed up once, and only our own words are added.
    cmd="$BOOT/cmdline.txt"
    [ -f "$cmd.hubs-backup" ] || cp "$cmd" "$cmd.hubs-backup"
    line=$(head -n 1 "$cmd")
    for word in quiet splash plymouth.ignore-serial-consoles logo.nologo vt.global_cursor_default=0; do
        case " $line " in *" $word "*) ;; *) line="$line $word" ;; esac
    done
    printf '%s\n' "$line" > "$cmd"
    cfg="$BOOT/config.txt"
    [ -f "$cfg.hubs-backup" ] || cp "$cfg" "$cfg.hubs-backup"
    if ! grep -q '^# HUBS Audio boot splash$' "$cfg"; then
        [ -z "$(tail -c 1 "$cfg")" ] || echo >> "$cfg"
        printf '# HUBS Audio boot splash\ndisable_splash=1\n' >> "$cfg"
    fi
}

remove_splash() {
    cmd="$BOOT/cmdline.txt"
    if [ -f "$cmd.hubs-backup" ]; then
        line=$(head -n 1 "$cmd")
        for word in splash plymouth.ignore-serial-consoles logo.nologo vt.global_cursor_default=0; do
            line=$(printf '%s\n' "$line" | sed "s/ $word\\( \\|\$\\)/\\1/g")
        done
        # "quiet" goes only if the original didn't have it.
        grep -q ' quiet\( \|$\)' "$cmd.hubs-backup" || line=$(printf '%s\n' "$line" | sed 's/ quiet\( \|$\)/\1/g')
        printf '%s\n' "$line" > "$cmd"
        rm -f "$cmd.hubs-backup"
        echo "  splash: boot text restored in $cmd"
    fi
    cfg="$BOOT/config.txt"
    if [ -f "$cfg.hubs-backup" ]; then
        sed -i '/^# HUBS Audio boot splash$/{N;d;}' "$cfg"
        rm -f "$cfg.hubs-backup"
    fi
}

do_install() {
    PY=$(command -v python3) || die "python3 not found"
    CAGE=$(command -v cage) || die "cage not found: sudo apt install cage"
    COG=$(command -v cog) || die "cog not found: sudo apt install cog"
    CHVT=$(command -v chvt) || die "chvt not found: sudo apt install kbd"
    [ -f "$PKG/dev-server.py" ] && [ -d "$PKG/www" ] || die "run this from the unpacked package folder"

    echo "Installing HUBS Audio autostart for user $RUN_USER"

    # The UI and backend, copied to a fixed place so units don't depend on
    # which package version was unpacked where.
    rm -rf "$DEST.new"
    mkdir -p "$DEST.new"
    cp -R "$PKG/www" "$PKG/dev-server.py" "$DEST.new/"
    [ -f "$PKG/VERSION" ] && cp "$PKG/VERSION" "$DEST.new/"
    rm -rf "$DEST"
    mv "$DEST.new" "$DEST"
    echo "  copied the UI and backend to $DEST"

    mkdir -p "$LIB"

    # An invisible pointer: a cursor theme whose every cursor is one clear
    # pixel. Cage and Cog both look cursors up by name in XCURSOR_PATH, so
    # nothing is drawn over the UI, mouse plugged in or not.
    rm -rf "$LIB/cursors"
    mkdir -p "$LIB/cursors/default/cursors"
    cp "$PKG/deploy/cursor/blank" "$LIB/cursors/default/cursors/left_ptr"
    for name in default arrow top_left_arrow pointer hand1 hand2 pointing_hand \
                text xterm ibeam watch wait progress left_ptr_watch half-busy \
                crosshair cross tcross grab grabbing openhand closedhand fleur \
                move all-scroll not-allowed no-drop forbidden help question_arrow \
                context-menu cell copy alias col-resize row-resize sb_h_double_arrow \
                sb_v_double_arrow ew-resize ns-resize nesw-resize nwse-resize \
                n-resize s-resize e-resize w-resize ne-resize nw-resize se-resize \
                sw-resize size_hor size_ver size_bdiag size_fdiag zoom-in zoom-out; do
        ln -s left_ptr "$LIB/cursors/default/cursors/$name"
    done
    printf '[Icon Theme]\nName=default\nComment=HUBS Audio kiosk: no visible pointer\n' \
        > "$LIB/cursors/default/index.theme"
    cat > "$LIB/kiosk-run" <<EOF
#!/bin/sh
# Started by hubs-kiosk.service on tty7 (the login prompt keeps tty1).
# The UI is only shown once the backend answers.
while ! ss -ltn "sport = :8000" | grep -q LISTEN; do sleep 1; done
# Display options from /etc/default/hubs-kiosk (see "fit to the panel" in
# www/app.js): KIOSK_SCREEN for a panel that cuts off the bottom or right,
# KIOSK_SCALE for an exact zoom.
URL="\${KIOSK_URL:-http://127.0.0.1:8000/}"
Q=""
[ -n "\${KIOSK_SCREEN:-}" ] && Q="screen=\$KIOSK_SCREEN"
[ -n "\${KIOSK_SCALE:-}" ] && Q="\${Q:+\$Q&}scale=\$KIOSK_SCALE"
# No mouse pointer on screen, unless KIOSK_CURSOR=show.
if [ "\${KIOSK_CURSOR:-}" != "show" ]; then
    export XCURSOR_PATH="$LIB/cursors" XCURSOR_THEME=default
    Q="\${Q:+\$Q&}cursor=none"
fi
[ -n "\$Q" ] && URL="\$URL?\$Q"
# Cog caches aggressively: start clean so an updated UI always shows.
rm -rf "\$HOME/.cache/cog" "\$HOME/.cache/wpe" "\$HOME/.cache/wpe-"* "\$HOME/.local/share/cog"
# -s lets Ctrl+Alt+F2 switch to a login prompt (Ctrl+Alt+F7 back).
# WebKit's process sandbox (bubblewrap) refuses to start from a system
# service ("bwrap: Unexpected capabilities but not setuid") and the browser
# exits, so it is off for the kiosk. The sandbox guards against untrusted
# web pages; the kiosk only ever loads the console's own pages from this Pi.
export WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1
# For the log: the capabilities this process holds (all zero is normal).
grep '^Cap' /proc/self/status | tr '\n' ' '; echo
exec $CAGE -s -- $COG "\$URL"
EOF
    chmod 0755 "$LIB/kiosk-run"

    cat > /usr/local/bin/kiosk <<'EOF'
#!/bin/sh
# Control the HUBS Audio kiosk. See deploy/autostart.sh.
SUDO=""; [ "$(id -u)" = 0 ] || SUDO=sudo
case "${1:-}" in
    stop)    $SUDO systemctl stop hubs-kiosk; $SUDO chvt 1
             echo "UI stopped; the screen shows the login prompt. It starts again at the next boot." ;;
    start)   $SUDO systemctl start hubs-backend hubs-kiosk ;;
    restart) $SUDO systemctl restart hubs-backend hubs-kiosk ;;
    off)     $SUDO systemctl disable --now hubs-kiosk; $SUDO chvt 1
             echo "UI off, and won't start at boot until: kiosk on" ;;
    on)      $SUDO systemctl enable --now hubs-backend hubs-kiosk
             echo "UI on, and starts at boot" ;;
    status)  systemctl --no-pager --lines=5 status hubs-backend hubs-kiosk ;;
    log)     $SUDO journalctl -b --no-pager -n 60 -u hubs-backend -u hubs-kiosk ;;
    *)       echo "usage: kiosk stop|start|restart|off|on|status|log" ; exit 1 ;;
esac
EOF
    chmod 0755 /usr/local/bin/kiosk

    if [ ! -f /etc/default/hubs-backend ] || [ "$DEMO_CONTROLS" = 1 ]; then
        if [ "$DEMO_CONTROLS" = 1 ]; then args="--host 0.0.0.0"; else args=""; fi
        cat > /etc/default/hubs-backend <<EOF
# Extra options for dev-server.py, e.g. --lanes 4, --login-required, --demo,
# or --host 0.0.0.0 to open the demo controls (/demo) from another device.
BACKEND_ARGS="$args"
EOF
    fi

    if [ ! -f /etc/default/hubs-kiosk ] || [ -n "$SCREEN" ]; then
        cat > /etc/default/hubs-kiosk <<EOF
# Display options for the HUBS Audio kiosk. After changing: kiosk restart
#   KIOSK_SCREEN=1024x600  fit the UI into this size, if the bottom or right
#                          edge is cut off (the loading screen shows the size
#                          the browser thinks the screen is)
#   KIOSK_SCALE=1.25       an exact zoom, instead of fitting automatically
#   KIOSK_CURSOR=show      show the mouse pointer (hidden by default)
KIOSK_SCREEN=$SCREEN
KIOSK_SCALE=
KIOSK_CURSOR=
EOF
    fi

    cat > "$UNITS/hubs-backend.service" <<EOF
# HUBS Audio reference backend (dev-server.py): serves the UI and its API on
# port 8000. Installed by deploy/autostart.sh.
[Unit]
Description=HUBS Audio backend (reference)
After=network.target

[Service]
User=$RUN_USER
EnvironmentFile=-/etc/default/hubs-backend
ExecStart=$PY $DEST/dev-server.py 8000 \$BACKEND_ARGS
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF

    cat > "$UNITS/hubs-kiosk.service" <<EOF
# HUBS Audio UI fullscreen (cage + cog) on its own console, tty7, so tty1
# keeps its login prompt: Ctrl+Alt+F2 (or F1) gives a prompt, Ctrl+Alt+F7
# comes back. The PAM/TTY settings give it a real login session on seat0,
# which is what lets cage take the display and touchscreen. Installed by
# deploy/autostart.sh.
[Unit]
Description=HUBS Audio kiosk (cage + cog on tty7)
# If it keeps failing, stop retrying after 5 tries in 2 minutes and leave the
# login prompt on screen (see why with: kiosk log).
StartLimitIntervalSec=120
StartLimitBurst=5
# An empty file named no-kiosk on the SD card's boot partition skips the UI.
ConditionPathExists=!$BOOT/no-kiosk
Wants=hubs-backend.service dbus.socket systemd-logind.service
After=hubs-backend.service systemd-user-sessions.service plymouth-quit-wait.service dbus.socket systemd-logind.service
Conflicts=getty@tty7.service
After=getty@tty7.service

[Service]
User=$RUN_USER
EnvironmentFile=-/etc/default/hubs-kiosk
# Bring the UI's console to the front, and the login prompt back when the UI
# stops ("+": as root, though the UI itself runs as $RUN_USER).
ExecStartPre=+$CHVT 7
ExecStart=$LIB/kiosk-run
ExecStopPost=+$CHVT 1
Restart=on-failure
RestartSec=2
PAMName=login
TTYPath=/dev/tty7
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
StandardInput=tty-fail
StandardOutput=journal
StandardError=journal
UtmpIdentifier=tty7
UtmpMode=user

[Install]
WantedBy=multi-user.target
EOF

    usermod -aG video,render,input "$RUN_USER" 2>/dev/null || true

    [ "$SPLASH" = 1 ] && install_splash

    systemctl daemon-reload
    systemctl enable hubs-backend.service hubs-kiosk.service >/dev/null 2>&1
    systemctl restart hubs-backend.service

    cat <<EOF

Done. Reboot to see it start on its own:   sudo reboot
(Or start it now:  kiosk start)

Getting back to a command prompt:
  * At the Pi's keyboard: Ctrl+Alt+F2 for a login prompt, Ctrl+Alt+F7 to go back.
  * Over SSH:  kiosk stop    UI off until the next boot
               kiosk off     UI won't start at boot until "kiosk on"
               kiosk log     what the backend and UI last printed
  * No keyboard or network: create an empty file named  no-kiosk  on the SD
    card's boot partition (from any computer); the next boot skips the UI.
EOF
    if [ "$DEMO_CONTROLS" = 1 ]; then
        echo
        echo "Demo controls: http://$(hostname -I | awk '{print $1}'):8000/demo on a laptop or phone"
        echo "on the same network."
    fi
}

do_remove() {
    echo "Removing HUBS Audio autostart"
    systemctl disable --now hubs-kiosk.service hubs-backend.service >/dev/null 2>&1 || true
    rm -f "$UNITS/hubs-kiosk.service" "$UNITS/hubs-backend.service" /usr/local/bin/kiosk
    rm -rf "$LIB" "$DEST"
    rm -f /etc/default/hubs-backend /etc/default/hubs-kiosk
    remove_splash
    systemctl daemon-reload
    chvt 1 2>/dev/null || true
    echo "Done: the screen shows the login prompt, and nothing starts at boot."
}

case "$ACTION" in
    install) do_install ;;
    remove)  do_remove ;;
    *)       sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
