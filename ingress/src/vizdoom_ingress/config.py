"""Static NGINX transport configuration; never interpolate untrusted HTTP headers as targets."""

# 600s PREPARE + six bounded 60s Game I/O operations + 60s scheduling/encoding margin.
# This is an idle read bound, independent of owner revocation and Human credentials.
WEBSOCKET_READ_SECONDS = 1020

COMMON = '''
worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/null emerg;
events { worker_connections 256; }
http {
    access_log off;
    server_tokens off;
    client_body_temp_path /tmp/body;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    client_max_body_size 1k;
    client_body_buffer_size 1k;
    client_header_buffer_size 1k;
    large_client_header_buffers 2 4k;
    client_header_timeout 2s;
    client_body_timeout 2s;
    keepalive_timeout 2s;
    keepalive_requests 100;
    send_timeout 2s;
    reset_timedout_connection on;
    map $http_upgrade $upgrade_connection { default upgrade; '' close; }
'''

PROXY = '''
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header Origin $http_origin;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $upgrade_connection;
    proxy_set_header Forwarded "";
    proxy_set_header X-Forwarded-For "";
    proxy_set_header X-Forwarded-Host "";
    proxy_set_header X-Forwarded-Proto "";
    proxy_set_header X-Real-IP "";
    proxy_connect_timeout 1s;
    proxy_send_timeout 2s;
    proxy_read_timeout 15s;
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_next_upstream off;
    proxy_max_temp_file_size 0;
    proxy_hide_header Server;
'''


def edge(host: str) -> str:
    return COMMON + '''
    limit_req_zone $binary_remote_addr zone=client_rate:1m rate=30r/s;
    limit_req_zone $server_name zone=total_rate:1m rate=300r/s;
    limit_conn_zone $binary_remote_addr zone=client_conn:1m;
    limit_conn_zone $server_name zone=total_conn:1m;
    server {
        listen 8443 ssl default_server;
        server_name _;
        ssl_certificate /tls/cert.pem;
        ssl_certificate_key /tls/key.pem;
        ssl_protocols TLSv1.2 TLSv1.3;
        ssl_session_tickets off;
        limit_req zone=client_rate burst=30 nodelay;
        limit_req zone=total_rate burst=100 nodelay;
        limit_req_status 429;
        limit_conn client_conn 16;
        limit_conn total_conn 128;
        limit_conn_status 429;
''' + f'''
        if ($http_host != "{host}") {{ return 403; }}
''' + '''
        if ($is_args != "") { return 403; }
        # Reject encoded / ambiguous paths rather than normalize across matches.
        if ($request_uri ~ "%|//|/\\.\\.?(/|$)") { return 400; }
''' + PROXY + f'''
        location ~ "^/matches/(?<match>[a-zA-Z0-9][a-zA-Z0-9._-]{{0,63}})/slots/(?<slot>[01])/ws/(control|frames)$" {{
            if (!-f /routes/$match-$slot/active) {{ return 404; }}
            proxy_pass http://unix:/routes/$match-$slot/front.sock;
            proxy_read_timeout {WEBSOCKET_READ_SECONDS}s;
        }}
''' + '''
        location ~ "^/matches/(?<match>[a-zA-Z0-9][a-zA-Z0-9._-]{0,63})/slots/(?<slot>[01])/" {
            if (!-f /routes/$match-$slot/active) { return 404; }
            proxy_pass http://unix:/routes/$match-$slot/front.sock;

        }
        location / { return 404; }
    }
}
'''


def gate(base: str, host: str) -> str:
    return COMMON + '''
    server {
        listen unix:/front/front.sock;
        server_name _;
''' + f'''
        if ($http_host != "{host}") {{ return 403; }}
''' + PROXY + f'''
        location = {base}/ws/control {{
            proxy_pass http://unix:/human.sock;
            proxy_read_timeout {WEBSOCKET_READ_SECONDS}s;
        }}
        location = {base}/ws/frames {{
            proxy_pass http://unix:/human.sock;
            proxy_read_timeout {WEBSOCKET_READ_SECONDS}s;
        }}
        location ^~ {base}/ {{
            proxy_pass http://unix:/human.sock;
''' + '''
        }
        location / { return 404; }
    }
}
'''


# A one-shot start marker prevents Docker restart from resurrecting any proxy.
# An independent heartbeat deadline shuts transport down even after host SIGKILL.
WATCH = """set -eu
(set -C; : > /lease/started) 2>/dev/null || exit 1
nginx -g 'daemon off;' &
proxy_pid=$!
trap 'kill -TERM "$proxy_pid" 2>/dev/null || true; wait "$proxy_pid" || true' EXIT
trap 'exit 0' TERM INT
while kill -0 "$proxy_pid" 2>/dev/null; do
    read -r deadline < /lease/deadline || exit 1
    [ "$(date +%s)" -lt "$deadline" ] || exit 1
    sleep 1 &
    wait $! || true
done
exit 1
"""
