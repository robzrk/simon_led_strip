#!/usr/bin/env bash
set -euo pipefail

SERVICE="led-playground.service"

usage() {
    echo "Usage: $0 {start|stop|restart|toggle|status}"
    exit 1
}

cmd="${1:-status}"

case "$cmd" in
    start)
        systemctl --user start "$SERVICE"
        echo "Started $SERVICE"
        ;;
    stop)
        systemctl --user stop "$SERVICE"
        echo "Stopped $SERVICE"
        ;;
    restart)
        systemctl --user restart "$SERVICE"
        echo "Restarted $SERVICE"
        ;;
    toggle)
        if systemctl --user is-active --quiet "$SERVICE"; then
            systemctl --user stop "$SERVICE"
            echo "Stopped $SERVICE"
        else
            systemctl --user start "$SERVICE"
            echo "Started $SERVICE"
        fi
        ;;
    status)
        systemctl --user status "$SERVICE" --no-pager -n 10
        ;;
    *)
        usage
        ;;
esac
