#!/bin/sh
# Start the HUBS Audio console at power-on: the backend, then the UI fullscreen
# on the Pi's screen. Run from the unpacked package folder:
#
#     sudo ./deploy/autostart.sh install                  # start at boot
#     sudo ./deploy/autostart.sh install --demo-controls  # + /demo page on the network
#     sudo ./deploy/autostart.sh install --splash         # + boot splash screen
#     sudo ./deploy/autostart.sh install --screen 1024x600  # if the bottom is cut off
#     sudo ./deploy/autostart.sh install --lean           # turn off services a console doesn't need
#     sudo ./deploy/autostart.sh install --protect        # SD card read-only (power-cut safe)
#     sudo ./deploy/autostart.sh install --hardware pi    # the console's real hardware
#     sudo ./deploy/autostart.sh install --backend "/opt/x/mybackend --port 8000"
#                                                         # your own backend instead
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
# copy in /opt/hubs-audio-ui. With --protect on, turn protection off first
# (`kiosk protect off`, reboot), install, then `kiosk protect on`.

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
LEAN=0
PROTECT=0
HARDWARE=""
BACKEND_CMD=""
SCREEN=""
while [ $# -gt 0 ]; do
    case "$1" in
        --demo-controls) DEMO_CONTROLS=1 ;;
        --splash) SPLASH=1 ;;
        --lean) LEAN=1 ;;
        --hardware)
            [ $# -gt 1 ] || die "--hardware needs a name: mock or pi"
            HARDWARE=$2; shift
            case "$HARDWARE" in mock|pi) ;; *) die "--hardware is mock or pi" ;; esac ;;
        --backend)
            [ $# -gt 1 ] || die "--backend needs the command that starts your backend"
            BACKEND_CMD=$2; shift ;;
        --protect) PROTECT=1 ;;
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
    rm -rf /usr/share/plymouth/themes/hubs
}

# Services a console has no use for, which only take memory (Samba alone
# took a quarter of the bench Pi's). Bluetooth is left alone: headsets may
# use it. Each one switched off is recorded, so `remove` switches it back on.
LEAN_SERVICES="smbd nmbd winbind samba-ad-dc cups cups-browsed ModemManager"
LEAN_RECORD=/etc/hubs-audio-ui.lean

make_lean() {
    for svc in $LEAN_SERVICES; do
        if [ "$(systemctl is-enabled "$svc.service" 2>/dev/null)" = enabled ]; then
            systemctl disable --now "$svc.service" >/dev/null 2>&1 || true
            grep -qx "$svc" "$LEAN_RECORD" 2>/dev/null || echo "$svc" >> "$LEAN_RECORD"
            echo "  lean: turned off $svc"
        fi
    done
}

undo_lean() {
    [ -f "$LEAN_RECORD" ] || return 0
    while read -r svc; do
        [ -n "$svc" ] && systemctl enable --now "$svc.service" >/dev/null 2>&1 && echo "  lean: turned $svc back on"
    done < "$LEAN_RECORD"
    rm -f "$LEAN_RECORD"
}

# Protection: Raspberry Pi OS's overlay file system. The SD card is mounted
# read-only and every change is kept in memory and dropped at the next boot,
# so a power cut can't corrupt the card. It also means nothing installed or
# changed survives a reboot until protection is turned off again.
protected_now() { [ "$(findmnt -n -o FSTYPE / 2>/dev/null)" = overlay ]; }

do_install() {
    if protected_now; then
        die "the SD card is protected (read-only), so an install wouldn't survive a reboot.
Turn protection off, reboot, install, then turn it back on:
    kiosk protect off && sudo reboot"
    fi
    if [ "$PROTECT" = 1 ]; then
        command -v raspi-config >/dev/null || die "--protect needs raspi-config (Raspberry Pi OS)"
    fi
    PY=$(command -v python3) || die "python3 not found"
    CAGE=$(command -v cage) || die "cage not found: sudo apt install cage"
    COG=$(command -v cog) || die "cog not found: sudo apt install cog"
    CHVT=$(command -v chvt) || die "chvt not found: sudo apt install kbd"
    SETPRIV=$(command -v setpriv) || die "setpriv not found: sudo apt install util-linux"
    command -v curl >/dev/null || die "curl not found: sudo apt install curl"
    [ -f "$PKG/dev-server.py" ] && [ -d "$PKG/www" ] || die "run this from the unpacked package folder"

    echo "Installing HUBS Audio autostart for user $RUN_USER"

    # The UI and backend, copied to a fixed place so units don't depend on
    # which package version was unpacked where.
    rm -rf "$DEST.new"
    mkdir -p "$DEST.new"
    cp -R "$PKG/www" "$PKG/dev-server.py" "$PKG/hubs_hw" "$DEST.new/"
    [ -f "$PKG/VERSION" ] && cp "$PKG/VERSION" "$DEST.new/"
    if [ "$HARDWARE" = pi ]; then
        # The C hardware layer (src/hardware), built here on the Pi.
        echo "  building the hardware library (src/hardware)"
        command -v cmake >/dev/null || apt-get install -y cmake >/dev/null
        pkg-config --exists 'libgpiod >= 2.0' || apt-get install -y libgpiod-dev >/dev/null
        cmake -S "$PKG" -B "$PKG/build" -DCMAKE_BUILD_TYPE=Release >/dev/null &&
            cmake --build "$PKG/build" --target hubshw >/dev/null ||
            die "the hardware library didn't build: run  cmake --build $PKG/build --target hubshw  to see why"
        cp "$PKG/build/libhubshw.so" "$DEST.new/"
        usermod -aG gpio,i2c,spi "$RUN_USER" 2>/dev/null || true
    fi
    rm -rf "$DEST"
    mv "$DEST.new" "$DEST"
    echo "  copied the UI and backend to $DEST"

    mkdir -p "$LIB"
    [ "$SPLASH" = 1 ] && install_splash

    # With the splash, it stays on screen until the UI takes the display: the
    # usual plymouth-quit (which clears it early, so boot text and the login
    # prompt flash up) is replaced by quitting with --retain-splash just
    # before the UI starts, the way desktop login screens do it.
    if [ -f /usr/share/plymouth/themes/hubs/hubs.plymouth ] && command -v plymouth >/dev/null; then
        SPLASH_AFTER="plymouth-start.service"
        SPLASH_UNIT="# The boot splash hands over to the UI directly (see ExecStartPre).
Conflicts=plymouth-quit.service
OnFailure=plymouth-quit.service"
        SPLASH_PRE="ExecStartPre=-+$(command -v plymouth) quit --retain-splash"
    else
        SPLASH_AFTER="plymouth-quit-wait.service"
        SPLASH_UNIT=""
        SPLASH_PRE=""
    fi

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
until curl -s -o /dev/null -m 2 http://127.0.0.1:8000/api/health; do sleep 1; done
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

# WebKit's process sandbox (bubblewrap) refuses to run while the process
# holds any capability, and the login session hands this one CAP_WAKE_ALARM.
# So every capability is dropped before the browser starts (setpriv). Should
# the browser still die at once, this boot runs it without the sandbox (a
# flag in the runtime directory, which is cleared at every boot): the kiosk
# only loads the console's own pages from this Pi, which is what the
# sandbox guards against.
FLAG="\${XDG_RUNTIME_DIR:-/tmp}/hubs-kiosk-nosandbox"
WATCHDOG_MARK="\${XDG_RUNTIME_DIR:-/tmp}/hubs-kiosk-watchdog"
rm -f "\$WATCHDOG_MARK"
if [ -e "\$FLAG" ]; then
    echo "kiosk: running without WebKit's sandbox (it failed earlier this boot)"
    export WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1
fi
started=\$(date +%s)
# -s lets Ctrl+Alt+F2 switch to a login prompt (Ctrl+Alt+F7 back).
$SETPRIV --inh-caps=-all --ambient-caps=-all -- $CAGE -s -- $COG "\$URL" &
browser=\$!

# Watchdog: the UI asks the backend for status every second, and the
# backend reports how long ago that last happened (GET /api/health). If it
# stops for 30 s twice running, the screen has frozen: the browser is
# restarted. A backend without /api/health turns the watchdog off. Timings
# can be changed in /etc/default/hubs-kiosk (WATCHDOG_GRACE, _EVERY, _STALE).
(
    sleep "\${WATCHDOG_GRACE:-90}"
    misses=0
    while kill -0 "\$browser" 2>/dev/null; do
        ago=\$(curl -s -m 3 http://127.0.0.1:8000/api/health | sed -n 's/.*"ui_seen_ago": *\\([0-9]*\\).*/\\1/p')
        if [ -n "\$ago" ] && [ "\$ago" -ge "\${WATCHDOG_STALE:-30}" ]; then misses=\$((misses + 1)); else misses=0; fi
        if [ "\$misses" -ge 2 ]; then
            echo "kiosk: the screen hasn't updated for \$ago s; restarting it"
            touch "\$WATCHDOG_MARK"
            kill "\$browser"
            exit 0
        fi
        sleep "\${WATCHDOG_EVERY:-15}"
    done
) &

wait "\$browser"
status=\$?
# A quick exit means the sandbox failed, unless the watchdog did it.
if [ "\$status" -ne 0 ] && [ \$((\$(date +%s) - started)) -lt 20 ] && [ ! -e "\$FLAG" ] && [ ! -e "\$WATCHDOG_MARK" ]; then
    echo "kiosk: the browser exited at once (status \$status); next try without WebKit's sandbox"
    touch "\$FLAG"
fi
exit "\$status"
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
    protect)
        case "${2:-}" in
            on)  $SUDO raspi-config nonint do_overlayfs 0 &&
                 echo "Protection is set: the SD card goes read-only from the next boot. sudo reboot" ;;
            off) $SUDO raspi-config nonint do_overlayfs 1 &&
                 echo "Protection is off from the next boot; changes then stick again. sudo reboot" ;;
            *)   if [ "$(findmnt -n -o FSTYPE /)" = overlay ]; then
                     echo "Protected: the SD card is read-only; changes are lost at reboot."
                 else
                     echo "Not protected: changes are written to the SD card."
                 fi
                 echo "usage: kiosk protect on|off" ;;
        esac ;;
    *)       echo "usage: kiosk stop|start|restart|off|on|status|log|protect [on|off]" ; exit 1 ;;
esac
EOF
    chmod 0755 /usr/local/bin/kiosk

    if [ ! -f /etc/default/hubs-backend ] || [ "$DEMO_CONTROLS" = 1 ] || [ -n "$HARDWARE" ]; then
        args=""
        [ "$DEMO_CONTROLS" = 1 ] && args="--host 0.0.0.0"
        [ -n "$HARDWARE" ] && args="${args:+$args }--hardware $HARDWARE"
        # The demo controls need the simulator, which real hardware turns off.
        [ "$DEMO_CONTROLS" = 1 ] && [ "$HARDWARE" = pi ] && args="$args --sim"
        cat > /etc/default/hubs-backend <<EOF
# Extra options for dev-server.py, e.g. --lanes 4, --login-required, --demo,
# --hardware pi (the console's real hardware), or --host 0.0.0.0 to open the
# demo controls (/demo) from another device. After changing: kiosk restart
BACKEND_ARGS="$args"
EOF
    fi
    if [ -n "$BACKEND_CMD" ]; then
        BACKEND_EXEC=$BACKEND_CMD
        BACKEND_DESC="HUBS Audio backend"
    else
        BACKEND_EXEC="$PY $DEST/dev-server.py 8000 \$BACKEND_ARGS"
        BACKEND_DESC="HUBS Audio backend (dev-server.py)"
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
    # Drawing speed. Measured on the bench Pi Zero 2 W, WebKit took 0.5-1.3 s
    # to paint each new screen through the graphics chip (Skia on the
    # VideoCore GPU). These are added to an existing file too, once each.
    kiosk_setting() {
        grep -q "^#* *$1=" /etc/default/hubs-kiosk || printf '%s\n' "$2" >> /etc/default/hubs-kiosk
    }
    kiosk_setting WEBKIT_SKIA_ENABLE_CPU_RENDERING "
# Draw with the processor rather than the Pi's graphics chip, which is slow
# at it. Put a # in front to draw with the graphics chip again (kiosk restart).
WEBKIT_SKIA_ENABLE_CPU_RENDERING=1"
    kiosk_setting WEBKIT_DISABLE_COMPOSITING_MODE "
# Only if screens are still slow to appear: remove the # below (kiosk restart).
#WEBKIT_DISABLE_COMPOSITING_MODE=1"

    # The processor at full speed all the time: the default (ondemand) starts
    # each tap slowly and speeds up after. remove puts it back.
    cat > "$UNITS/hubs-cpu-speed.service" <<'EOF'
# HUBS Audio: run the processor at full speed (installed by deploy/autostart.sh).
[Unit]
Description=HUBS Audio: processor at full speed

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'for g in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do echo performance > "$g"; done'
ExecStop=/bin/sh -c 'for g in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do echo ondemand > "$g"; done'

[Install]
WantedBy=multi-user.target
EOF

    cat > "$UNITS/hubs-backend.service" <<EOF
# HUBS Audio backend: serves the UI and its API on port 8000 (API.md).
# Installed by deploy/autostart.sh; --backend replaces dev-server.py here.
[Unit]
Description=$BACKEND_DESC
After=network.target

[Service]
User=$RUN_USER
EnvironmentFile=-/etc/default/hubs-backend
WorkingDirectory=$DEST
ExecStart=$BACKEND_EXEC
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
After=hubs-backend.service systemd-user-sessions.service $SPLASH_AFTER dbus.socket systemd-logind.service
Conflicts=getty@tty7.service
After=getty@tty7.service
$SPLASH_UNIT

[Service]
User=$RUN_USER
EnvironmentFile=-/etc/default/hubs-kiosk
# Bring the UI's console to the front, and the login prompt back when the UI
# stops ("+": as root, though the UI itself runs as $RUN_USER).
$SPLASH_PRE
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

    [ "$LEAN" = 1 ] && make_lean

    systemctl daemon-reload
    systemctl enable hubs-backend.service hubs-kiosk.service hubs-cpu-speed.service >/dev/null 2>&1
    systemctl restart hubs-cpu-speed.service hubs-backend.service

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
    if [ "$PROTECT" = 1 ]; then
        echo
        echo "Protecting the SD card (read-only from the next boot)..."
        raspi-config nonint do_overlayfs 0 || die "raspi-config couldn't turn protection on"
        echo "  After the reboot, nothing written to the Pi is kept: to update or change"
        echo "  settings, run  kiosk protect off , reboot, make the change, then"
        echo "  kiosk protect on  and reboot."
    fi
    if [ "$DEMO_CONTROLS" = 1 ]; then
        echo
        echo "Demo controls: http://$(hostname -I | awk '{print $1}'):8000/demo on a laptop or phone"
        echo "on the same network."
    fi
}

do_remove() {
    protected_now && die "the SD card is protected (read-only): run  kiosk protect off , reboot, then remove"
    echo "Removing HUBS Audio autostart"
    # Protection switched on but not active yet (no reboot since): undo it too.
    if command -v raspi-config >/dev/null && [ "$(raspi-config nonint get_overlay_conf 2>/dev/null)" = 0 ]; then
        raspi-config nonint do_overlayfs 1 && echo "  SD card protection: turned off again"
    fi
    systemctl disable --now hubs-kiosk.service hubs-backend.service hubs-cpu-speed.service >/dev/null 2>&1 || true
    rm -f "$UNITS/hubs-kiosk.service" "$UNITS/hubs-backend.service" "$UNITS/hubs-cpu-speed.service" /usr/local/bin/kiosk
    rm -rf "$LIB" "$DEST"
    rm -f /etc/default/hubs-backend /etc/default/hubs-kiosk
    remove_splash
    undo_lean
    systemctl daemon-reload
    chvt 1 2>/dev/null || true
    echo "Done: the screen shows the login prompt, and nothing starts at boot."
}

case "$ACTION" in
    install) do_install ;;
    remove)  do_remove ;;
    *)       sed -n '2,31p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
