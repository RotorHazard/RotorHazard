#!/bin/sh
# Tests a Linux installer file by installing, running, updating and uninstalling it, for use on test systems only
# Usage: test_install.sh FILE app|service
#   app:      makes no changes to the system
#   service:  with all options; needs systemd, and a user set up by 'test_user.sh'
setup_file=$1
mode=$2
program_dir="$HOME/RH test/program dir"
data_dir="$HOME/RH test/data dir"
unset XDG_CONFIG_HOME XDG_DATA_HOME XDG_CACHE_HOME  # so the folders in the home directory are used

fail() {
    echo "TEST FAILED: $1"
    tail -n 40 "$program_dir/setup_env.log" "$HOME/server_out.txt" 2>/dev/null
    [ "$mode" != service ] || sudo journalctl --no-pager -n 40 -u rotorhazard.service
    exit 1
}

wait_for_server() {
    count=0
    until "$program_dir/runtime/python/bin/python3" -c "import urllib.request as r; r.urlopen('http://localhost:5000', timeout=5)" 2>/dev/null; do
        count=$((count + 1))
        [ $count -lt 40 ] || fail "No reply from the server"
        sleep 1
    done
    echo "Server replied"
}

run_app() {
    sh "$program_dir/start-server.sh" >"$HOME/server_out.txt" 2>&1 &
    wait_for_server
    sh "$program_dir/server-manager.sh" status || fail "Status is wrong while running"
    sh "$program_dir/server-manager.sh" status | grep "another window" || fail "State is wrong while running"
    if sh "$setup_file" --yes; then fail "Updated while the server was running"; fi
    pid=$(pgrep -f 'server\.py' 2>/dev/null || grep -lz '^server\.py$' /proc/[0-9]*/cmdline 2>/dev/null | cut -d / -f 3)
    kill $pid
    wait
    if sh "$program_dir/server-manager.sh" status; then fail "Status is wrong when stopped"; fi
}

options=
if [ "$mode" = service ]; then
    options="--service --serial --power --firewall"
    printf '[Service]\nExecStart=/bin/sleep 1000\n' | sudo tee /lib/systemd/system/rotorhazard.service >/dev/null
fi
echo "=== Settings folder that cannot be written to"
if XDG_CONFIG_HOME=/proc/none sh "$setup_file" --yes --dir "$program_dir" --data-dir "$data_dir"; then fail "Installed anyway"; fi
[ ! -e "$program_dir" ] || fail "Program folder was created"
echo "=== Install"
sh "$setup_file" --yes --dir "$program_dir" --data-dir "$data_dir" $options || fail "Install"
"$program_dir/.venv/bin/python" -m pip check || fail "Libraries"
[ -f "$HOME/.local/share/applications/rotorhazard-manager.desktop" ] || fail "Menu entries"

if [ "$mode" = service ]; then
    echo "=== Service"
    [ -f /lib/systemd/system/rotorhazard.service.old ] || fail "Earlier service file was not renamed"
    wait_for_server
    sh "$program_dir/server-manager.sh" status || fail "Status"
    sh "$program_dir/server-manager.sh" status | grep "firewall is off" || fail "Firewall status"
    echo "=== Menu"
    printf '\nz\n5\ny\n5\ny\n2\nx\n' | sh "$program_dir/server-manager.sh" || fail "Menu"
    sudo test -e /etc/sudoers.d/rotorhazard-server || fail "Shutdown rule was not put back"
    if systemctl is-active rotorhazard.service; then fail "Service was not stopped by the menu"; fi
    printf '3\ny\n1\nq\n' | sh "$program_dir/server-manager.sh" || fail "Menu when stopped"
    if systemctl is-enabled rotorhazard.service; then fail "Service is still enabled"; fi
    wait_for_server
    printf '3\ny\nx\n' | sh "$program_dir/server-manager.sh" || fail "Menu to enable service"
    systemctl is-enabled rotorhazard.service || fail "Service is not enabled"
    id -nG "$(id -un)" | grep -qw dialout || fail "Serial port group"
    sudo visudo -c || fail "Sudo rules"
    sudo grep "$(id -un) ALL=(root) NOPASSWD: /.*/shutdown" /etc/sudoers.d/rotorhazard-server || fail "Shutdown rule"
    echo "=== Shutdown permission without other sudo rights"
    sudo mv /etc/sudoers.d/rhtest-all /root/rhtest-all || fail "Removing sudo rights"
    sudo -k
    if sudo -n true 2>/dev/null; then fail "User still has other sudo rights"; fi
    sudo -k -n shutdown --help >/dev/null || fail "Shutdown permission"
    method=$(cd "$program_dir/src/server" && "$program_dir/.venv/bin/python" -c "from util import system_power as s; print(s.get_linux_method())")
    echo "Method used by the server: $method"
    [ "$method" = sudo ] || fail "Shutdown permission was not detected by the server"
    sudo mv /root/rhtest-all /etc/sudoers.d/rhtest-all || fail "Restoring sudo rights"
    echo "=== Stop and start"
    sh "$program_dir/server-manager.sh" stop || fail "Stop"
    if systemctl is-active rotorhazard.service; then fail "Service was not stopped"; fi
    sh "$program_dir/server-manager.sh" start || fail "Start"
    wait_for_server
else
    echo "=== Run"
    run_app
    printf 'x\n' | sh "$program_dir/server-manager.sh" | grep "Run the server here" || fail "Menu"
fi

echo "=== Update"
[ -f "$data_dir/config.json" ] || fail "Data folder was not used"
touch "$data_dir/keep.txt" "$program_dir/src/old_file.txt" "$program_dir/runtime/python/kept.txt" "$program_dir/.venv/kept.txt"
sh "$setup_file" --yes >"$HOME/update_out.txt" || { cat "$HOME/update_out.txt"; fail "Update"; }
cat "$HOME/update_out.txt"
grep "existing Python .* from the earlier install" "$HOME/update_out.txt" || fail "Python message"
[ ! -e "$program_dir/src/old_file.txt" ] || fail "Old files were left"
[ -e "$program_dir/runtime/python/kept.txt" ] && [ -e "$program_dir/.venv/kept.txt" ] || fail "Python was not kept"
[ ! -e "$program_dir/existing_python.txt" ] || fail "Python is not from the installer"
if [ "$mode" = service ]; then
    wait_for_server
    echo "=== Turn options off and on"
    sh "$program_dir/server-manager.sh" options --yes --no-service --no-power || fail "Options off"
    if systemctl is-enabled rotorhazard.service; then fail "Service is still enabled"; fi
    sudo test ! -e /etc/sudoers.d/rotorhazard-server || fail "Shutdown rule was not removed"
    sh "$program_dir/server-manager.sh" options --yes --service --power || fail "Options on"
    systemctl is-enabled rotorhazard.service || fail "Service is not enabled"
else
    run_app
    cp -R "$program_dir/runtime/python" "$HOME/other python" || fail "Copying Python"
fi

echo "=== Uninstall"
sh "$program_dir/server-manager.sh" uninstall --yes || fail "Uninstall"
[ ! -e "$program_dir" ] || fail "Program folder was left"
[ -f "$data_dir/keep.txt" ] || fail "Data folder was not kept"
[ ! -e "$HOME/.local/share/applications/rotorhazard-manager.desktop" ] || fail "Menu entries were left"
[ ! -e /etc/systemd/system/rotorhazard.service ] || fail "Service was left"
if [ "$mode" = service ]; then
    sudo test ! -e /etc/sudoers.d/rotorhazard-server || fail "Shutdown rule was left"
fi
[ -z "$(ls -A "$HOME/.cache" 2>/dev/null | grep rotorhazard-setup)" ] || fail "Temporary files were left"

if [ "$mode" = app ]; then
    echo "=== Overwrite an install done by hand, in the default folders"
    server_dir="$HOME/RotorHazard/src/server"
    mkdir -p "$server_dir/plugins/my_plugin" "$server_dir/plugins/rh_data_export_csv"
    echo 'RELEASE_VERSION = "4.0.0"' >"$server_dir/server.py"
    echo '{"GENERAL": {"HTTP_PORT": 5000}}' >"$server_dir/config.json"
    echo old >"$server_dir/database.db"
    sh "$setup_file" --yes || fail "Install over one done by hand"
    [ "$(cat "$HOME/rh-data/database.db")" = old ] && [ -f "$HOME/rh-data/config.json" ] || fail "Old data was not copied"
    [ -d "$HOME/rh-data/plugins/my_plugin" ] && [ ! -e "$HOME/rh-data/plugins/rh_data_export_csv" ] || fail "Plugins were not copied correctly"
    [ ! -e "$server_dir/database.db" ] || fail "Earlier install was not overwritten"
    sh "$HOME/RotorHazard/server-manager.sh" uninstall --yes || fail "Uninstall from the default folder"
    [ ! -e "$HOME/RotorHazard" ] || fail "Default program folder was left"

    for venv in .venv src/server/venv; do
        echo "=== Keep the Python of an install done by hand ($venv)"
        program_dir="$HOME/RH test/by hand/$venv dir"
        data_dir="$HOME/RH test/by hand/$venv data"
        server_dir="$program_dir/src/server"
        python="$program_dir/$venv/bin/python"
        mkdir -p "$server_dir/logs"
        echo 'RELEASE_VERSION = "4.0.0"' >"$server_dir/server.py"
        echo '{"GENERAL": {"HTTP_PORT": 5000}}' >"$server_dir/config.json"
        "$HOME/other python/bin/python3" -m venv "$program_dir/$venv" || fail "Creating virtual environment"
        printf '%s\n' "0 [INFO] server Python venv: $program_dir/$venv" "0 [INFO] server Program path: $server_dir" >"$server_dir/logs/rh_1.log"
        touch "$program_dir/$venv/kept.txt"
        for num in 1 2; do
            sh "$setup_file" --yes --dir "$program_dir" --data-dir "$data_dir" || fail "Install $num"
            [ "$(head -n 1 "$program_dir/existing_python.txt")" = "$python" ] || fail "Python was not kept"
            [ -e "$program_dir/$venv/kept.txt" ] || fail "Virtual environment was replaced"
            sh "$program_dir/server-manager.sh" status | grep "Python: .*$venv" || fail "Python is not in the status"
        done
        run_app
        sh "$program_dir/server-manager.sh" uninstall --yes || fail "Uninstall with Python kept"
        "$python" -m pip check || fail "Virtual environment was not left"
        [ ! -e "$program_dir/runtime" ] && [ ! -e "$server_dir/server.py" ] || fail "Program files were left"
    done
fi
echo "ALL TESTS PASSED"
