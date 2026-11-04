#!/usr/bin/env bash
# 운영 상태·대시보드·로그·DB 조회. 서비스를 시작·중지하거나 데이터를 바꾸지 않는다.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/operations.sh"

usage() {
    ui_banner '슬슬 모니터링' '사용법 · 무엇이든 조회만 하고 서비스는 바꾸지 않습니다'
    ui_section '상태와 공지 처리 현황'
    ui_usage_row './view.sh' '서비스가 켜져 있는지 확인'
    ui_usage_row './view.sh dashboard' '공지 처리 현황과 조치가 필요한 공지'
    ui_usage_row './view.sh dashboard --watch' '대시보드를 5초마다 새로고침 (종료 Ctrl+C)'
    ui_section '로그'
    ui_usage_row './view.sh logs' '봇 최근 로그 100줄을 읽기 쉽게 보기'
    ui_usage_row './view.sh logs search' '모든 서비스·보관 로그·수동 로그 검색'
    ui_usage_row './view.sh logs search --from 2026-10-26 --user 홍길동' '한국 시각·사용자별 검색'
    ui_usage_row './view.sh logs search --action 완료 --text 실패 --all' '행위·문구 검색, 전체 결과 보기'
    ui_usage_row './view.sh logs bot --follow' '최근 로그 후 실시간으로 계속 보기'
    ui_usage_row './view.sh logs bot --tail 300' '더 오래된 로그까지 보기'
    ui_usage_row './view.sh logs all --follow' '봇·OAuth·ngrok·DB 로그 함께 보기'
    ui_usage_row './view.sh logs bot --raw' '가공하지 않은 원본 로그 (진단용)'
    ui_usage_row './view.sh logs manual' '수동 공지 등록·수정·삭제의 성공·실패 기록'
    ui_info '서비스 이름: bot(기본), oauth, ngrok, postgres, all, manual'
    ui_section 'DB와 설정'
    ui_usage_row './view.sh db' '읽기 전용 psql 접속 (종료: \q)'
    ui_usage_row './view.sh schema' 'DB 테이블 목록'
    ui_usage_row './view.sh config' '설정값을 출력하지 않고 Compose 설정 검증'
    ui_footer '로그를 공유하기 전에 토큰·개인정보를 가리세요.' '공지·백업 관리는 ./admin.sh'
}

fail_usage() {
    usage >&2
    exit 2
}

operation="${1:-status}"
log_service="bot"
log_tail=100
log_follow=false
log_raw=false
dashboard_watch=false
log_search=false
search_args=()

case "$operation" in
    --help|-h)
        [[ $# -eq 1 ]] || fail_usage
        usage
        exit 0
        ;;
    status|db|schema|config)
        # 인자 없는 ./view.sh는 status와 같다.
        [[ $# -le 1 ]] || fail_usage
        ;;
    dashboard)
        shift
        while [[ $# -gt 0 ]]; do
            case "$1" in
                --watch|-w)
                    [[ "$dashboard_watch" == false ]] || fail_usage
                    dashboard_watch=true
                    shift
                    ;;
                *)
                    fail_usage
                    ;;
            esac
        done
        ;;
    logs)
        shift
        if [[ "${1:-}" == search ]]; then
            log_search=true
            shift
            while [[ $# -gt 0 ]]; do
                case "$1" in
                    --service|--from|--to|--user|--action|--text|--limit)
                        [[ $# -ge 2 ]] || fail_usage
                        search_args+=("$1" "$2")
                        shift 2 ;;
                    --raw|--all) search_args+=("$1"); shift ;;
                    *) fail_usage ;;
                esac
            done
        fi
        service_set=false
        while [[ $# -gt 0 && "$log_search" == false ]]; do
            case "$1" in
                bot|oauth|ngrok|postgres|all|manual)
                    [[ "$service_set" == false ]] || fail_usage
                    log_service="$1"
                    service_set=true
                    shift
                    ;;
                --follow|-f)
                    [[ "$log_follow" == false ]] || fail_usage
                    log_follow=true
                    shift
                    ;;
                --raw)
                    [[ "$log_raw" == false ]] || fail_usage
                    log_raw=true
                    shift
                    ;;
                --tail)
                    [[ $# -ge 2 ]] || fail_usage
                    [[ "$2" =~ ^[1-9][0-9]*$ ]] || fail_usage
                    log_tail="$2"
                    shift 2
                    ;;
                --tail=*)
                    log_tail="${1#--tail=}"
                    [[ "$log_tail" =~ ^[1-9][0-9]*$ ]] || fail_usage
                    shift
                    ;;
                *)
                    fail_usage
                    ;;
            esac
        done
        ;;
*)
        fail_usage
        ;;
esac

require_operations

search_logs() (
    local service file archive selected='all' index
    local -a args=() services=(bot oauth ngrok postgres)
    for ((index=0; index<${#search_args[@]}; index++)); do
        if [[ "${search_args[index]}" == --service ]]; then
            selected="${search_args[index+1]}"
            unset 'search_args[index]' 'search_args[index+1]'
            break
        fi
    done
    case "$selected" in bot|oauth|ngrok|postgres|manual|all) ;; *) fail_usage ;; esac
    local work
    work="$(mktemp -d "${TMPDIR:-/tmp}/seulseul-logs-XXXXXX")"
    trap 'rm -rf -- "$work"' EXIT
    for service in "${services[@]}"; do
        if [[ "$selected" != all && "$selected" != "$service" ]]; then continue; fi
        file="$work/$service.log"
        if ! compose logs --no-color --timestamps --tail all "$service" > "$file"; then
            ui_warn "$service 현재 로그를 읽지 못했습니다. 보관 로그는 계속 검색합니다." >&2
        fi
        args+=(--source "$service" "$file")
        archive="$manual_log_dir/archive/$service"
        if [[ -d "$archive" && ! -L "$archive" ]]; then
            for file in "$archive"/*.log; do
                [[ -f "$file" && ! -L "$file" ]] && args+=(--source "$service" "$file")
            done
        fi
    done
    if [[ "$selected" == all || "$selected" == manual ]]; then
        args+=(--source manual "$manual_log_file")
    fi
    ui_banner '슬슬 전체 로그 검색' '현재 컨테이너 + 재배포 전 보관 로그 + 수동 공지 기록'
    ui_info '시각은 한국 시간 · 결과는 최신 순 · 사용자 기록이 없는 행은 사용자 검색에서 제외'
    echo
    python3 "$ops_root/scripts/log_search.py" "${args[@]}" ${search_args[@]+"${search_args[@]}"}
)

format_logs() {
    local service="$1"
    local tail="$2"
    local follow="$3"
    local raw="$4"
    local mode='최근 로그'
    local -a services=("$service")
    local -a log_args=(logs --no-color --tail "$tail")

    if [[ "$service" == manual ]]; then
        show_manual_logs "$tail" "$follow" "$raw"
        return
    fi
    if [[ "$service" == all ]]; then
        services=(bot oauth ngrok postgres)
    fi
    if [[ "$follow" == true ]]; then
        log_args+=(-f)
        mode+=' + 실시간 추적'
    fi

    ui_banner '슬슬 운영 로그' "대상 ${service} · ${mode}"
    if [[ "$raw" == true ]]; then
        ui_info '표시 형식: Docker 원본 로그 (--raw). 식별자·개인정보가 포함될 수 있습니다.'
        if [[ "$follow" == true ]]; then
            ui_hint '종료: Ctrl+C (서비스는 중지하지 않음)'
        fi
        echo
        compose "${log_args[@]}" "${services[@]}"
        return
    fi

    ui_info '표시 형식: 시각 | 상태 | 주체 | 작업 결과'
    ui_info "상태: 정상 · 주의 · 오류 · 무시 (최근 ${tail}줄)"
    if [[ "$follow" == true ]]; then
        ui_hint '종료: Ctrl+C (서비스는 중지하지 않음)'
    else
        ui_hint '계속 지켜보려면 --follow, 더 오래된 기록은 --tail 300'
    fi
    echo

    compose "${log_args[@]}" "${services[@]}" | humanize_logs
}

# 수동 공지 처리 기록(scripts/notice.sh가 남긴 파일)을 같은 형식으로 보여 준다.
show_manual_logs() {
    local tail="$1" follow="$2" raw="$3" mode='최근 기록'
    local -a tail_args=(-n "$tail")
    if [[ "$follow" == true ]]; then
        tail_args+=(-f)
        mode+=' + 실시간 추적'
    fi
    ui_banner '슬슬 수동 공지 기록' "$mode"
    ui_info "기록 위치: $manual_log_file"
    if [[ ! -f "$manual_log_file" ]]; then
        echo
        ui_info '아직 수동 공지 기록이 없습니다. ./admin.sh notice 로 처리하면 남습니다.'
        return
    fi
    if [[ "$raw" == true ]]; then
        ui_info '표시 형식: 원본 기록 (--raw)'
        echo
        tail "${tail_args[@]}" "$manual_log_file"
        return
    fi
    ui_info '표시 형식: 시각 | 상태 | 주체 | 작업 결과 · 원본은 --raw'
    echo
    tail "${tail_args[@]}" "$manual_log_file" | humanize_logs
}

# Docker 로그와 수동 공지 기록을 "시각 | 상태 | 주체 | 작업 결과"로 바꾼다. 표준 입력을 읽는다.
humanize_logs() {
    local use_color=0
    if [[ -t 1 ]]; then
        use_color=1
    fi
    awk -v use_color="$use_color" -f "$ops_root/scripts/log_format.awk"
}

show_dashboard() {
    compose run --rm --no-deps -T bot python -m seulseul.notices.dashboard | ui_paint
}

case "$operation" in
    dashboard)
        if [[ "$dashboard_watch" == true ]]; then
            trap 'printf "\n"; ui_ok "대시보드 새로고침을 종료했습니다."; exit 130' INT TERM
            while true; do
                ui_clear
                show_dashboard
                printf '\n'
                ui_hint '5초마다 새로고침합니다 · 종료: Ctrl+C'
                sleep 5
            done
        fi
        show_dashboard
        ;;
    status)
        ui_banner '슬슬 서비스 상태' "$(TZ=Asia/Seoul date '+%m/%d %H:%M') 기준"
        ui_section '서비스'
        show_services
        ui_footer '공지 처리 현황: ./view.sh dashboard' '봇 로그: ./view.sh logs bot' \
            '시작·재배포: ./run.sh   중지: ./stop.sh'
        ;;
    logs)
        if [[ "$log_search" == true ]]; then
            search_logs
        else
            format_logs "$log_service" "$log_tail" "$log_follow" "$log_raw"
        fi
        ;;
    db)
        ui_banner '슬슬 DB 조회' '읽기 전용 psql'
        ui_info '읽기 전용 옵션으로 접속합니다. 쓰기 설정을 해제하지 마세요.'
        ui_hint '테이블 목록: \dt   종료: \q'
        echo
        compose exec -e PGOPTIONS='-c default_transaction_read_only=on' postgres \
            sh -c 'exec psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
        ;;
    schema)
        ui_banner '슬슬 DB 테이블 목록' '읽기 전용'
        echo
        compose exec -T -e PGOPTIONS='-c default_transaction_read_only=on' postgres \
            sh -c 'exec psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\dt"'
        ;;
    config)
        ui_banner '슬슬 설정 검증' '값은 출력하지 않습니다'
        echo
        ui_ok 'Compose 설정 형식이 올바릅니다.'
        ui_info 'DB 연결과 Slack·AI 키가 실제로 유효한지는 검증하지 않습니다.'
        ui_footer '적용하려면 ./run.sh 로 재생성하세요.'
        ;;
esac
