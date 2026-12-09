#!/bin/sh
set -eu

# The image directs its native error log to stderr. Consume it before Docker
# collects it because nginx can attach raw request details to diagnostics.
log_dir=$(mktemp -d)
trap 'rm -f "$log_dir/errors"; rmdir "$log_dir"' EXIT
mkfifo "$log_dir/errors"
awk '
    {
        level = $3 ~ /^\[(debug|info|notice|warn|error|crit|alert|emerg)\]$/ ? $3 : "[error]"
        connection = $5 ~ /^\*[0-9]+$/ ? " connection=" substr($5, 2) : ""
        # Remove the native prefix before classifying the diagnostic. Never emit its text.
        message = $0
        sub(/^[0-9\/]+ [0-9:]+ \[[a-z]+\] [0-9]+#[0-9]+: (\*[0-9]+ )?/, "", message)
        reason = "diagnostic (detail omitted)"
        if (message ~ /^connect\(\) failed/) reason = "upstream connection failed"
        else if (message ~ /^upstream timed out/) reason = "upstream timed out"
        else if (message ~ /^upstream prematurely closed/) reason = "upstream closed early"
        else if (message ~ /^SSL_do_handshake\(\) failed/) reason = "TLS handshake failed"
        else if (message ~ /^client sent /) reason = "client request rejected"
        else if (message ~ /^start worker process/) reason = "worker started"
        else if (message ~ /^signal [0-9]+ /) reason = "signal received"
        printf "nginx %s %s%s\n", level, reason, connection > "/dev/stderr"
        fflush("/dev/stderr")
    }
' < "$log_dir/errors" &
filter_pid=$!

nginx -e stderr -g 'daemon off;' 2> "$log_dir/errors" &
nginx_pid=$!
trap 'kill -QUIT "$nginx_pid" 2>/dev/null || true' TERM INT QUIT

# A signal can interrupt wait before nginx has finished draining requests.
status=0
while :; do
    wait "$nginx_pid" && status=0 || status=$?
    kill -0 "$nginx_pid" 2>/dev/null || break
done
wait "$filter_pid"
exit "$status"
