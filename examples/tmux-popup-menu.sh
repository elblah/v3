#!/bin/bash
# AI Coder Popup Menu for TMUX
#
# HOW TO INSTALL
# Append something like this to your .tmux.conf
#
# AICODER_MENU_BIN="/home/blah/poc/aicoder/v3/examples/tmux-popup-menu.sh"
# bind-key b run-shell -b "$AICODER_MENU_BIN"
# bind -n M-z run-shell -b "$AICODER_MENU_BIN"
# bind -n M-y run-shell -b "$AICODER_MENU_BIN yolo"
# bind -n M-d run-shell -b "$AICODER_MENU_BIN detail"
# bind -n M-h run-shell -b "$AICODER_MENU_BIN thinking"
# bind -n M-e run-shell -b "$AICODER_MENU_BIN effort"
# bind -n M-f run-shell -b "$AICODER_MENU_BIN sandbox"
# bind -n M-s run-shell -b "$AICODER_MENU_BIN save"
# bind -n M-i run-shell -b "$AICODER_MENU_BIN inject"
# Quick-inject with command-prompt: prompt, set-buffer (tmux cmd, no shell), then run script
# bind -n M-I command-prompt -p "Inject:" "set-buffer -b aicoder-inject \"%1\" \; run-shell -b '$AICODER_MENU_BIN inject-raw'"
# bind -n M-2 command-prompt -p "Inject:" "set-buffer -b aicoder-inject \"%1\" \; run-shell -b '$AICODER_MENU_BIN inject-raw'"
# bind -n M-3 command-prompt -p "ACommand:" "set-buffer -b aicoder-cmd \"%1\" \; run-shell -b '$AICODER_MENU_BIN command-raw'"
# bind -n M-x run-shell -b "$AICODER_MENU_BIN stop"
# bind -n M-4 run-shell -b "$AICODER_MENU_BIN stop"
# No-prompt variant (abort immediately, no y/N):
# bind -n M-X run-shell -b "$AICODER_MENU_BIN stop-force"
# bind -n M-k run-shell -b "$AICODER_MENU_BIN kill"
# bind -n M-g run-shell -b "$AICODER_MENU_BIN debug"
# bind -n M-q run-shell -b "$AICODER_MENU_BIN quit"

# Socket directory (uses TMPDIR or /tmp)
SOCKET_DIR="${TMPDIR:-/tmp}/aicoder-sockets"

# JSON parser (prefer gojq, fall back to jq, else use grep)
JSON_PARSER=""
if command -v gojq &>/dev/null; then
    JSON_PARSER="gojq"
elif command -v jq &>/dev/null; then
    JSON_PARSER="jq"
fi

pane_id=$(tmux display-message -p "#{pane_id}")
pane_numeric="${pane_id#%}"  # Remove % prefix if present

# Show error message and exit
show_error() {
    local msg="$1"
    tmux display-message -d 5000 "AI Coder: $msg"
    exit
}

if [[ -z "$pane_id" ]]; then
    show_error "No pane id..."
    exit 1
fi

# Find socket for current pane
find_socket() {
    # Try exact pane ID match first: aicoder-<pid>-<pane_id>-<random>.socket
    local socket=$(ls -tr1 "$SOCKET_DIR" \
         | grep -E "aicoder-[0-9]+-${pane_numeric}-.*"
    )

    [[ -z "$socket" ]] && return

    while read -r LINE; do
        SOCKFILE="${SOCKET_DIR}/${LINE}"
        if ! nc -w 1 -U -z "$SOCKFILE" &> /dev/null; then
            rm "$SOCKFILE"
            continue
        fi
        if [[ -z "$SSENT" ]]; then
            echo "$SOCKFILE"
            local SSENT=1
        fi
    done <<< "$socket"
}

# Send command to socket and return response
send_command() {
    local socket="$1"
    local cmd="$2"
    echo "$cmd" | nc -U "$socket" 2>/dev/null || echo ""
}

# Parse JSON field using gojq/jq or grep fallback
parse_json() {
    local json="$1"
    local field="$2"

    if [ -n "$JSON_PARSER" ]; then
        echo "$json" | $JSON_PARSER -r ".$field // empty" 2>/dev/null
    else
        # Fallback: grep for "field":value
        echo "$json" | grep -o "\"$field\":[^,}]*" | sed 's/.*://' | tr -d '"'
    fi
}

# Parse a field inside the response "data" object (e.g. {"data":{"model":"x"}})
parse_data_json() {
    local json="$1"
    local field="$2"

    if [ -n "$JSON_PARSER" ]; then
        echo "$json" | $JSON_PARSER -r ".data.${field} // empty" 2>/dev/null
    else
        # Fallback: grep for "field":value
        echo "$json" | grep -o "\"$field\":[^,}]*" | sed 's/.*://' | tr -d '"'
    fi
}

# Parse an array field inside the response "data" object (e.g. {"data":{"levels":["a","b"]}})
# Prints one item per line.
parse_data_list() {
    local json="$1"
    local field="$2"

    if [ -n "$JSON_PARSER" ]; then
        echo "$json" | $JSON_PARSER -r "(.data.${field} // []) | .[]" 2>/dev/null
    else
        # Fallback: grab the bracketed list and split it on commas
        echo "$json" | grep -o "\"$field\":\[[^]]*\]" | sed 's/.*\[//' | tr -d '"]' \
            | tr ',' '\n' | sed 's/^ *//;s/ *$//' | grep -v '^$'
    fi
}

# Check if boolean field is true in JSON
parse_bool() {
    local json="$1"
    local field="$2"
    local value

    if [ -n "$JSON_PARSER" ]; then
        value=$(echo "$json" | $JSON_PARSER -r ".data.${field} // false" 2>/dev/null)
    else
        value=$(echo "$json" | grep -o "\"$field\":true" | wc -l)
    fi

    if [ "$value" = "true" ] || [ "$value" = "1" ]; then
        return 0
    else
        return 1
    fi
}

# ==================================================
# Menu Display
# ==================================================

# Show main popup menu
show_menu() {
    local socket="$1"

    # Get current status from socket
    local status_json=$(send_command "$socket" "status")

    # Parse status
    local yolo_enabled="OFF"
    local detail_enabled="OFF"
    local detail_tty_enabled="OFF"
    local sandbox_enabled="OFF"
    local debug_enabled="OFF"
    local processing="Idle"

    if parse_bool "$status_json" "yolo_enabled"; then
        yolo_enabled="ON"
    fi
    if parse_bool "$status_json" "detail_enabled"; then
        detail_enabled="ON"
    fi
    if parse_bool "$status_json" "detail_tty_enabled"; then
        detail_tty_enabled="ON"
    fi
    if parse_bool "$status_json" "sandbox_enabled"; then
        sandbox_enabled="ON"
    fi
    if parse_bool "$status_json" "debug_enabled"; then
        debug_enabled="ON"
    fi
    if parse_bool "$status_json" "processing"; then
        processing="RUNNING"
    fi

    # Active model, shown as a non-selectable header row.
    # Prefer the dedicated "model" command; older servers only have it in "status".
    local model
    model=$(parse_data_json "$(send_command "$socket" "model")" "model")
    [[ -z "$model" ]] && model=$(parse_data_json "$status_json" "model")
    [[ -z "$model" ]] && model="unknown"
    model=${model//#/##}   # tmux format escape, model names may contain '#'

    # Thinking mode + reasoning effort (both open a second-stage menu)
    local thinking_mode
    thinking_mode=$(parse_data_json "$status_json" "thinking")
    [[ -z "$thinking_mode" ]] && thinking_mode="?"
    local effort_level
    effort_level=$(parse_data_json "$status_json" "reasoning_effort")
    [[ -z "$effort_level" ]] && effort_level="unset"
    thinking_mode=${thinking_mode//#/##}
    effort_level=${effort_level//#/##}

    response_file="$TMP/aicoder_menu_resp_${pane_numeric}.tmp"
    rm "$response_file"
    tmux display-menu -T "#[align=centre]AICoder" \
        -- \
        "-model: ${model}"                      "" "" \
        "Stop Processing (${processing})"        x "run-shell -b 'echo stop > ${response_file}'" \
        "Stop Force (no prompt)"                 X "run-shell -b 'echo stop-force > ${response_file}'" \
        "Toggle YOLO (${yolo_enabled})"          y "run-shell -b 'echo yolo > ${response_file}'" \
        "Toggle Detail (${detail_enabled})"      d "run-shell -b 'echo detail > ${response_file}'" \
        "Toggle Detail-TTY (${detail_tty_enabled})" t "run-shell -b 'echo dt > ${response_file}'" \
        "Toggle Sandbox-FS (${sandbox_enabled})" f "run-shell -b 'echo sandbox > ${response_file}'" \
        "Toggle Sandbox-NET (snet)"              n "run-shell -b 'echo snet > ${response_file}'" \
        "Toggle Sandbox-Disk (sdisk)"            d "run-shell -b 'echo sdisk > ${response_file}'" \
        "Thinking Mode (${thinking_mode})"       h "run-shell -b 'echo thinking > ${response_file}'" \
        "Reasoning Effort (${effort_level})"     e "run-shell -b 'echo effort > ${response_file}'" \
        "Force Compact (1 round)" c  "run-shell -b 'echo forcecompact1 > ${response_file}'" \
        "Force Compact (leave 1 round)" C  "run-shell -b 'echo forcecompactleave1 > ${response_file}'" \
        "Unlimited Retries" u  "run-shell -b 'echo unlimitedretries > ${response_file}'" \
        "Inject Message"    i  "run-shell -b 'echo inject > ${response_file}'" \
        "Save Session"      s  "run-shell -b 'echo save > ${response_file}'" \
        "Clear Scrollback"   l  "run-shell -b 'echo clear > ${response_file}'" \
        "Kill"              K  "run-shell -b 'echo kill > ${response_file}'" \
        "Toggle Debug (${debug_enabled})" g  "run-shell -b 'echo debug > ${response_file}'" \
        "Quit"              Q  "run-shell -b 'echo quit > ${response_file}'"

    for i in {1..20}; do
        [[ -e "$response_file" ]] && break
        sleep 0.5
    done

    cat "$response_file"
    rm "$response_file"
}

# ==================================================
# Action Execution
# ==================================================

# Second-stage menu: tmux display-menu, then wait for the picked token.
# Usage: run_submenu <title> <response_file> <name> <key> <command> ...
# Prints the picked token (empty when the menu was dismissed).
run_submenu() {
    local title="$1"
    local response_file="$2"
    shift 2

    rm -f "$response_file"
    tmux display-menu -T "#[align=centre]${title}" -- "$@"

    for i in {1..20}; do
        [[ -e "$response_file" ]] && break
        sleep 0.5
    done

    cat "$response_file" 2>/dev/null
    rm -f "$response_file"
}

# Execute the selected action
execute_action() {
    local socket="$1"
    local choice="$2"

    # Get current status for toggles
    local status_json=$(send_command "$socket" "status")

    local cmd=""
    local display_msg=""
    local display_duration=3000

    case "$choice" in
        # Toggles
        "yolo"*)
            if parse_bool "$status_json" "yolo_enabled"; then
                cmd="yolo off"
                display_msg="YOLO Mode: OFF"
            else
                cmd="yolo on"
                display_msg="YOLO Mode: ON (auto-approve enabled)"
            fi
            ;;
        "detail"*)
            if parse_bool "$status_json" "detail_enabled"; then
                cmd="detail off"
                display_msg="Detail Mode: OFF"
            else
                cmd="detail on"
                display_msg="Detail Mode: ON"
            fi
            ;;
        "sandbox"*)
            if parse_bool "$status_json" "sandbox_enabled"; then
                cmd="sandbox off"
                display_msg="Sandbox: OFF (filesystem unrestricted)"
            else
                cmd="sandbox on"
                display_msg="Sandbox: ON (filesystem protected)"
            fi
            ;;

        # Actions
        "stop"*)
            cmd="stop"
            display_msg="Processing stopped"
            display_duration=2000
            ;;
        "inject"*)
            cmd="inject"
            display_msg="Injecting Message"
            display_duration=2000
            ;;
        "clear"*)
            tmux clear-history -t "$pane_id"
            display_msg="Scrollback cleared"
            display_duration=2000
            ;;
        "quit"*)
            cmd="quit"
            display_msg="Quit"
            display_duration=2000
            ;;
        "kill"*)
            cmd="kill"
            display_msg="Kill"
            display_duration=2000
            ;;

        "save"*)
            cmd="save"
            display_msg="Session saved"
            ;;
        "unlimitedretries"*)
            cmd="command /retry limit 0"
            display_msg="Unlimited retries"
            ;;
        "forcecompact"*)
            cmd="command /compact force 1"
            display_msg="Force Compact 1 Round"
            ;;
        "forcecompactleave1"*)
            cmd="command /compact force -1"
            display_msg="Force Compact Leave 1 Round"
            ;;
        "snet"*)
            cmd="command /snet toggle"
            display_msg="Sandbox Metwork (snet) Toggle"
            ;;
        "sdisk"*)
            cmd="command /sdisk toggle"
            display_msg="Sandbox Disk (sdisk) Toggle"
            ;;
        "dt"*)
            cmd="command /detail tty"
            display_msg="Detail TTY Toggle"
            ;;
        "debug"*)
            if parse_bool "$status_json" "debug_enabled"; then
                cmd="debug off"
                display_msg="Debug Mode: OFF"
            else
                cmd="debug on"
                display_msg="Debug Mode: ON"
            fi
            ;;

        "thinking"*)
            # Second-stage menu: pick the thinking mode
            local current_mode
            current_mode=$(parse_data_json "$status_json" "thinking")
            [[ -z "$current_mode" ]] && current_mode="default"
            local sub_file="$TMP/aicoder_menu_sub_${pane_numeric}.tmp"
            local def_mark="" on_mark="" off_mark=""
            [[ "$current_mode" == "default" ]] && def_mark=" *"
            [[ "$current_mode" == "on" ]] && on_mark=" *"
            [[ "$current_mode" == "off" ]] && off_mark=" *"
            local picked
            picked=$(run_submenu "Thinking Mode" "$sub_file" \
                "-Current: ${current_mode}" "" "" \
                "Default${def_mark}" d "run-shell -b 'echo default > ${sub_file}'" \
                "On${on_mark}"       o "run-shell -b 'echo on > ${sub_file}'" \
                "Off${off_mark}"     f "run-shell -b 'echo off > ${sub_file}'")
            if [ -z "$picked" ]; then
                exit 0
            fi
            cmd="command /thinking ${picked}"
            display_msg="Thinking Mode: ${picked}"
            ;;
        "effort"*)
            # Second-stage menu: the effort ladder is defined by the active model
            # (REASONING_EFFORT_VALID in the aicoder process), so read it from status.
            local -a valid_efforts=()
            local level levels
            levels=$(parse_data_list "$status_json" "reasoning_effort_valid")
            while IFS= read -r level; do
                [[ -n "$level" ]] && valid_efforts+=("$level")
            done <<< "$levels"

            if [ "${#valid_efforts[@]}" -eq 0 ]; then
                tmux display-message -d 5000 "AI Coder: model exposes no reasoning effort levels"
                exit 0
            fi

            local current_effort
            current_effort=$(parse_data_json "$status_json" "reasoning_effort")
            local sub_file="$TMP/aicoder_menu_sub_${pane_numeric}.tmp"
            local keys="123456789abcdefghijklmnopqrstuvwxyz"
            local -a menu_args=("-Current: ${current_effort:-unset}" "" "")
            local idx=0 key label
            for level in "${valid_efforts[@]}"; do
                key="${keys:$idx:1}"
                idx=$((idx + 1))
                label="${level//#/##}"
                [[ "$level" == "$current_effort" ]] && label="${label} *"
                menu_args+=("$label" "$key" "run-shell -b 'echo ${level} > ${sub_file}'")
                [[ $idx -ge ${#keys} ]] && break
            done

            local picked
            picked=$(run_submenu "Reasoning Effort" "$sub_file" "${menu_args[@]}")
            if [ -z "$picked" ]; then
                exit 0
            fi
            cmd="command /thinking effort ${picked}"
            display_msg="Reasoning Effort: ${picked}"
            ;;
        "stats"*)
            # Get stats and format for display
            local stats_json=$(send_command "$socket" "stats")
            local api_req=$(parse_json "$stats_json" "api_requests" 2>/dev/null || echo "?")
            local msg_sent=$(parse_json "$stats_json" "messages_sent" 2>/dev/null || echo "?")
            display_msg="API: ${api_req} | Sent: ${msg_sent}"
            display_duration=5000
            ;;

        # Cancel
        "0"*|""|q|Q)
            exit 0
            ;;

        *)
            show_error "Invalid choice: $choice"
            exit 1
            ;;
    esac

    # Execute the command if set
    if [ -n "$cmd" ]; then
        local response=$(send_command "$socket" "$cmd")

        # Check for errors in response
        if echo "$response" | grep -q '"status":"error"'; then
            local error_msg=$(parse_json "$response" "message" 2>/dev/null || echo "Unknown error")
            tmux display-message -d 5000 "AI Coder: ERROR - $error_msg"
            exit 1
        fi

        # Display success message
        tmux display-message -d "$display_duration" "AI Coder: $display_msg"
    fi
}

# ==================================================
# Main Execution
# ==================================================

# Check if running inside tmux
if [ -z "${TMUX:-}" ]; then
    echo "This script must be run from within tmux" >&2
    echo "Usage: bind-key a run-shell -b '$(realpath "$0")'" >&2
    exit 1
fi

# Find socket for current pane
SOCKET=$(find_socket)

# Check if socket exists
if [ -z "$SOCKET" ]; then
    show_error "No AI Coder session found in pane."
    exit
fi

if [ ! -S "$SOCKET" ]; then
    show_error "Socket not found or invalid: $SOCKET"
    exit
fi

# Return socket path only (for other scripts to reuse socket-finding logic)
if [[ "$1" == "get-socket-path" ]]; then
    echo "$SOCKET"
    exit 0
fi

# Handle inject-raw: read from tmux buffer (set by command-prompt via set-buffer).
# Using set-buffer avoids shell injection — tmux command, not sh -c.
# NOTE: double-quotes in input may truncate (minor data loss, not injection).
if [[ "$1" == "inject-raw" ]]; then
    msg=$(tmux show-buffer -b aicoder-inject 2>/dev/null)
    tmux delete-buffer -b aicoder-inject 2>/dev/null
    if [[ -z "$msg" ]]; then
        exit 0
    fi
    encoded=$(echo -n "$msg" | base64 -w0 2>/dev/null || echo -n "$msg" | base64)
    resp=$(echo "inject-text $encoded" | nc -N -w 3 -U "$SOCKET" 2>/dev/null)
    rc=$?
    if [[ "$rc" -ne 0 ]]; then
        show_error "Socket error (exit $rc)"
    fi
    if echo "$resp" | jq -e '.status=="success" and .data.injected==true' >/dev/null 2>&1; then
        tmux display-message -d 5000 "#[fg=black,bg=green]AI Coder: injected ok"
    else
        err=$(echo "$resp" | jq -r '.message // "unknown"' 2>/dev/null || echo "unknown")
        show_error "#[fg=red]inject failed: $err"
    fi
    exit 0
fi

# Handle command-raw: read command from tmux buffer, send to socket's command endpoint.
# Prepends "/" automatically so user types "tmux wintitle on" not "/tmux wintitle on".
if [[ "$1" == "command-raw" ]]; then
    cmd=$(tmux show-buffer -b aicoder-cmd 2>/dev/null)
    tmux delete-buffer -b aicoder-cmd 2>/dev/null
    if [[ -z "$cmd" ]]; then
        exit 0
    fi
    # Prepend / if missing so user doesn't need to type it
    if [[ "$cmd" != /* ]]; then
        cmd="/$cmd"
    fi
    resp=$(echo "command $cmd" | nc -N -w 3 -U "$SOCKET" 2>/dev/null)
    rc=$?
    if [[ "$rc" -ne 0 ]]; then
        show_error "Socket error (exit $rc)"
    fi
    if echo "$resp" | jq -e '.status=="success"' >/dev/null 2>&1; then
        tmux display-message -d 5000 "#[fg=black,bg=green]AI Coder: command sent: $cmd"
    else
        err=$(echo "$resp" | jq -r '.message // "unknown"' 2>/dev/null || echo "unknown")
        show_error "#[fg=red]command failed: $err"
    fi
    exit 0
fi

if [[ ! -n "$1" ]]; then
    # Get user choice from menu
    CHOICE=$(show_menu "$SOCKET")
else
    CHOICE=$1
fi

# Execute action if choice was made
if [ -n "$CHOICE" ]; then
    # Confirm destructive actions. `stop-force` is the explicit no-prompt
    # variant meant for single-keystroke bindings (e.g. M-x).
    if [[ "$CHOICE" != "stop-force"* ]] && \
       [[ "$CHOICE" == "stop"* || "$CHOICE" == "kill"* || "$CHOICE" == "clear"* ]]; then
        label="stop"
        [[ "$CHOICE" == "kill"* ]] && label="kill"
        [[ "$CHOICE" == "clear"* ]] && label="clear"
        confirm_file="/tmp/aicoder_confirm_${pane_numeric}"
        rm -f "$confirm_file"
        tmux command-prompt -p "${label} AI Coder? (y/N): " \
            "run-shell -b 'echo \"%1\" > \"$confirm_file\"'"
        for i in {1..100}; do
            [[ -f "$confirm_file" ]] && break
            sleep 0.1
        done
        ans=$(cat "$confirm_file" 2>/dev/null)
        rm -f "$confirm_file"
        [[ "$ans" != "y" && "$ans" != "Y" ]] && exit 0
    fi
    execute_action "$SOCKET" "$CHOICE"
fi
