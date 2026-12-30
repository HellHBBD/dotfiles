#!/usr/bin/env bash
# Arch Linux / Hyprland：逐級恢復音訊服務
# 以一般使用者執行，不需要 sudo。

set -uo pipefail

STOP_GRACE=4
STOP_FORCE_WAIT=12
START_WAIT=18
QUERY_TIMEOUT=10

log() {
    printf '%s\n' "$*"
}

if ((EUID == 0)); then
    log '[FAIL] 不要使用 sudo 執行。'
    exit 1
fi

for cmd in systemctl timeout wpctl pactl pw-dump grep; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        log "[FAIL] 缺少指令：$cmd"
        exit 1
    fi
done

unit_state() {
    timeout -k 1s 3s systemctl --user show "$1" \
        --property=ActiveState --value 2>/dev/null
}

# 確認相關服務沒有尚未完成的 systemd 工作。
ensure_idle() {
    local jobs

    jobs=$(timeout -k 1s 4s systemctl --user list-jobs \
        --no-legend --no-pager 2>/dev/null) || return 1

    if grep -Eq \
        '^[[:space:]]*[0-9]+[[:space:]]+(audio-output-policy|wireplumber|pipewire-pulse|pipewire)\.service[[:space:]]' \
        <<<"$jobs"; then
        log '[FAIL] 仍有未完成的音訊服務工作：'
        log "$jobs"
        return 1
    fi

    return 0
}

# 確認指定服務沒有尚未完成的工作。
unit_idle() {
    local unit=$1 jobs pattern

    jobs=$(timeout -k 1s 4s systemctl --user list-jobs \
        --no-legend --no-pager 2>/dev/null) || return 1

    pattern="^[[:space:]]*[0-9]+[[:space:]]+${unit//./\\.}[[:space:]]"

    ! grep -Eq "$pattern" <<<"$jobs"
}

is_down() {
    local state

    state=$(unit_state "$1") || return 1

    [[ "$state" == inactive || "$state" == failed ]]
}

# 先正常停止，逾時後強制結束指定服務。
stop_unit() {
    local unit=$1 i rc=0

    log "  [STOP] $unit"

    timeout -k 1s 5s \
        systemctl --user --no-block stop "$unit" || rc=$?

    if ((rc != 0)); then
        log "  [WARN] stop 請求 exit=$rc，檢查實際狀態"
    fi

    for ((i = 0; i < STOP_GRACE; i++)); do
        if is_down "$unit" && unit_idle "$unit"; then
            log "  [PASS] $unit 已停止"
            return 0
        fi
        sleep 1
    done

    log "  [WARN] $unit 超過 ${STOP_GRACE}s，發送 SIGKILL"

    timeout -k 1s 5s systemctl --user kill \
        --kill-whom=all \
        --signal=SIGKILL "$unit" ||
        log '  [WARN] SIGKILL 請求失敗，繼續確認狀態'

    for ((i = 0; i < STOP_FORCE_WAIT; i++)); do
        if is_down "$unit" && unit_idle "$unit"; then
            log "  [PASS] $unit 已結束"
            return 0
        fi
        sleep 1
    done

    log "  [FAIL] $unit 無法安全停止"
    return 1
}

# 啟動服務，並確認實際進入 active 狀態。
start_unit() {
    local unit=$1 i state rc=0

    log "  [START] $unit"

    timeout -k 1s 5s \
        systemctl --user --no-block start "$unit" || rc=$?

    if ((rc != 0)); then
        log "  [FAIL] $unit start exit=$rc"
        return 1
    fi

    for ((i = 0; i < START_WAIT; i++)); do
        state=$(unit_state "$unit") || state=unknown

        if [[ "$state" == active ]] && unit_idle "$unit"; then
            log "  [PASS] $unit active"
            return 0
        fi

        if [[ "$state" == failed ]] && unit_idle "$unit"; then
            log "  [FAIL] $unit failed"
            return 1
        fi

        sleep 1
    done

    log "  [FAIL] $unit 啟動超過 ${START_WAIT}s"
    return 1
}

check_control() {
    local name rc

    for name in wpctl pactl pw-dump; do
        case "$name" in
        wpctl)
            timeout -k 2s "${QUERY_TIMEOUT}s" \
                wpctl status >/dev/null 2>&1
            rc=$?
            ;;
        pactl)
            timeout -k 2s "${QUERY_TIMEOUT}s" \
                pactl info >/dev/null 2>&1
            rc=$?
            ;;
        pw-dump)
            timeout -k 2s "${QUERY_TIMEOUT}s" \
                pw-dump >/dev/null 2>&1
            rc=$?
            ;;
        esac

        if ((rc != 0)); then
            log "  [FAIL] $name exit=$rc"
            return 1
        fi

        log "  [PASS] $name"
    done

    return 0
}

verify_stage() {
    local answer

    sleep 2

    # 任一查詢失敗，立即進入下一階段。
    check_control || return 1

    if [[ -t 0 ]]; then
        if read -r -t 30 \
            -p '請播放音訊確認有聲音嗎？[y/N] ' answer; then
            printf '\n'

            case "$answer" in
            y | Y | yes | YES) return 0 ;;
            esac
        else
            printf '\n'
        fi

        log '  [FAIL] 未確認有聲音'
        return 1
    fi

    log '  [WARN] 非互動模式：僅確認控制面，未驗證聲音'
    return 0
}

log '== 準備：停止自訂音訊政策服務 =='

stop_unit audio-output-policy.service || exit 2

log '== 階段 1：停止並重新啟動 WirePlumber =='

stop_unit wireplumber.service || exit 2

if start_unit wireplumber.service && verify_stage; then
    log '[PASS] 第一階段恢復完成'
    exit 0
fi

log '== 階段 2：停止整組音訊服務並重新啟動 =='

ensure_idle || {
    log '[FAIL] 上階段工作尚未完成，停止操作'
    exit 2
}

# 先停止上層服務，再停止 PipeWire。
for unit in \
    wireplumber.service \
    pipewire-pulse.service \
    pipewire.service; do
    stop_unit "$unit" || exit 2
done

# 先啟動 PipeWire，再啟動相依服務。
for unit in \
    pipewire.service \
    pipewire-pulse.service \
    wireplumber.service; do
    start_unit "$unit" || exit 2
done

if verify_stage; then
    log '[PASS] 第二階段恢復完成'
    exit 0
fi

log '[FAIL] 兩個階段均未恢復音訊'
log '請保留日誌，不再自動重試。'
log 'journalctl --user -b -u wireplumber -u pipewire -u pipewire-pulse -n 100 --no-pager'

exit 1
