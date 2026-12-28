#!/usr/bin/env bash
# 集群控制面事实采集脚本：输出带标记的原始采集段，由 detectors/k8s_cluster.py 解析。
# 认证信息只通过 kubeconfig 或本地凭证引用在执行期读取，不写入命令文本与输出。

set -u

ENTRY_MODE="${DEVOPS_CLUSTER_ENTRY_MODE:-direct_api}"
API_SERVER="${DEVOPS_API_SERVER:-}"
KUBECONFIG_PATH="${DEVOPS_KUBECONFIG:-}"
TOKEN_REF="${DEVOPS_API_TOKEN_REF:-}"
API_TIMEOUT="${DEVOPS_API_TIMEOUT:-15}"

CA_CERT=""
CLIENT_CERT=""
CLIENT_KEY=""
BEARER_TOKEN=""
RESOLVED_SERVER="$API_SERVER"
TMP_DIR=""

cleanup() {
  if [ -n "$TMP_DIR" ] && [ -d "$TMP_DIR" ]; then
    rm -f "$TMP_DIR"/* 2>/dev/null || true
    rmdir "$TMP_DIR" 2>/dev/null || true
  fi
}
trap cleanup EXIT

_begin() { printf '__DEVOPS_CLUSTER_GROUP_BEGIN__ %s\n' "$1"; }
_end() { printf '__DEVOPS_CLUSTER_GROUP_END__ %s\n' "$1"; }
_emit() {
  _begin "$1"
  printf '%s\n' "$2"
  _end "$1"
}
_escape_error() {
  printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr '\n' ' '
}
_emit_error() {
  _begin "$1"
  printf '{"error": "%s"}\n' "$(_escape_error "$2")"
  _end "$1"
}

_resolve_path() {
  case "$2" in
    /*) printf '%s' "$2" ;;
    *) printf '%s/%s' "$1" "$2" ;;
  esac
}

_init_temp_dir() {
  if [ -z "$TMP_DIR" ]; then
    TMP_DIR=$(mktemp -d 2>/dev/null) || return 1
  fi
}

# kubeadm 生成的 admin.conf 通常使用 *-data 字段，需解码到临时目录供 curl/etcdctl 使用。
_load_kubeconfig_auth() {
  [ -n "$KUBECONFIG_PATH" ] && [ -r "$KUBECONFIG_PATH" ] || return 1
  local base_dir ca ca_data cert cert_data key key_data token server
  base_dir=$(dirname "$KUBECONFIG_PATH")
  ca=$(awk '/certificate-authority:/ {print $2; exit}' "$KUBECONFIG_PATH")
  ca_data=$(awk '/certificate-authority-data:/ {print $2; exit}' "$KUBECONFIG_PATH")
  cert=$(awk '/client-certificate:/ {print $2; exit}' "$KUBECONFIG_PATH")
  cert_data=$(awk '/client-certificate-data:/ {print $2; exit}' "$KUBECONFIG_PATH")
  key=$(awk '/client-key:/ {print $2; exit}' "$KUBECONFIG_PATH")
  key_data=$(awk '/client-key-data:/ {print $2; exit}' "$KUBECONFIG_PATH")
  token=$(awk '/[[:space:]]token:/ {print $2; exit}' "$KUBECONFIG_PATH")
  server=$(awk '/[[:space:]]server:/ {print $2; exit}' "$KUBECONFIG_PATH")

  [ -z "$RESOLVED_SERVER" ] && RESOLVED_SERVER="$server"

  if [ -n "$ca_data" ] && _init_temp_dir; then
    CA_CERT=$(printf '%s' "$ca_data" | base64 -d > "$TMP_DIR/ca.crt" 2>/dev/null && printf '%s' "$TMP_DIR/ca.crt")
  elif [ -n "$ca" ]; then
    CA_CERT=$(_resolve_path "$base_dir" "$ca")
  fi
  if [ -n "$cert_data" ] && _init_temp_dir; then
    CLIENT_CERT=$(printf '%s' "$cert_data" | base64 -d > "$TMP_DIR/client.crt" 2>/dev/null && printf '%s' "$TMP_DIR/client.crt")
  elif [ -n "$cert" ]; then
    CLIENT_CERT=$(_resolve_path "$base_dir" "$cert")
  fi
  if [ -n "$key_data" ] && _init_temp_dir; then
    CLIENT_KEY=$(printf '%s' "$key_data" | base64 -d > "$TMP_DIR/client.key" 2>/dev/null && printf '%s' "$TMP_DIR/client.key")
  elif [ -n "$key" ]; then
    CLIENT_KEY=$(_resolve_path "$base_dir" "$key")
  fi
  BEARER_TOKEN="$token"
}

_load_token_ref() {
  case "$TOKEN_REF" in
    env:*)
      BEARER_TOKEN=$(printenv "${TOKEN_REF#env:}" 2>/dev/null || true)
      ;;
    "")
      :
      ;;
    *)
      [ -r "$TOKEN_REF" ] && BEARER_TOKEN=$(tr -d '\r\n' < "$TOKEN_REF")
      ;;
  esac
}

curl_api() {
  local path="$1" out
  local -a args=(-fsS --max-time "$API_TIMEOUT")
  if [ -n "$CA_CERT" ]; then
    args+=("--cacert" "$CA_CERT")
  else
    args+=("-k")
  fi
  if [ -n "$CLIENT_CERT" ] && [ -n "$CLIENT_KEY" ]; then
    args+=("--cert" "$CLIENT_CERT" "--key" "$CLIENT_KEY")
  elif [ -n "$BEARER_TOKEN" ]; then
    args+=("-H" "Authorization: Bearer ${BEARER_TOKEN}")
  fi
  out=$(curl "${args[@]}" "${RESOLVED_SERVER}${path}" 2>&1) || {
    printf '%s' "$out" >&2
    return 1
  }
  printf '%s' "$out"
}

collect_segment() {
  local name="$1"
  shift
  local body error
  if body=$("$@" 2>&1); then
    _emit "$name" "$body"
  else
    error=$(_escape_error "$body")
    _emit_error "$name" "$error"
  fi
}

segment_api_readyz() { curl_api /readyz; }
segment_api_livez() { curl_api /livez; }
segment_api_version() { curl_api /version; }
segment_nodes() { curl_api /api/v1/nodes; }
segment_leases() { curl_api /apis/coordination.k8s.io/v1/namespaces/kube-system/leases; }
segment_daemonsets() { curl_api /apis/apps/v1/namespaces/kube-system/daemonsets; }
segment_pods() { curl_api /api/v1/namespaces/kube-system/pods; }
segment_events() { curl_api /api/v1/namespaces/kube-system/events; }
segment_configmaps() { curl_api /api/v1/namespaces/kube-system/configmaps; }
segment_all_daemonsets() { curl_api /apis/apps/v1/daemonsets; }

segment_etcd_status() {
  command -v etcdctl >/dev/null 2>&1 || { printf 'etcdctl_unavailable' >&2; return 1; }
  local -a env_args=()
  [ -n "$CA_CERT" ] && env_args+=("ETCDCTL_CACERT=$CA_CERT")
  [ -n "$CLIENT_CERT" ] && env_args+=("ETCDCTL_CERT=$CLIENT_CERT")
  [ -n "$CLIENT_KEY" ] && env_args+=("ETCDCTL_KEY=$CLIENT_KEY")
  [ -n "$RESOLVED_SERVER" ] && env_args+=("ETCDCTL_ENDPOINTS=${RESOLVED_SERVER}")
  env ETCDCTL_API=3 "${env_args[@]}" etcdctl endpoint status --write-out=json
}

segment_etcd_health() {
  command -v etcdctl >/dev/null 2>&1 || { printf 'etcdctl_unavailable' >&2; return 1; }
  local -a env_args=()
  [ -n "$CA_CERT" ] && env_args+=("ETCDCTL_CACERT=$CA_CERT")
  [ -n "$CLIENT_CERT" ] && env_args+=("ETCDCTL_CERT=$CLIENT_CERT")
  [ -n "$CLIENT_KEY" ] && env_args+=("ETCDCTL_KEY=$CLIENT_KEY")
  [ -n "$RESOLVED_SERVER" ] && env_args+=("ETCDCTL_ENDPOINTS=${RESOLVED_SERVER}")
  env ETCDCTL_API=3 "${env_args[@]}" etcdctl endpoint health
}

segment_manifests() {
  local file
  for file in /etc/kubernetes/manifests/*.yaml; do
    [ -f "$file" ] || { printf 'manifests_unavailable' >&2; return 1; }
    printf '--- %s\n' "$(basename "$file")"
    cat "$file"
  done
}

segment_certificates() {
  local file component expire
  for file in /etc/kubernetes/pki/*.crt; do
    [ -f "$file" ] || { printf 'certificates_unavailable' >&2; return 1; }
    component=$(basename "$file" .crt)
    expire=$(openssl x509 -in "$file" -noout -enddate 2>/dev/null | cut -d= -f2)
    [ -n "$expire" ] && printf '%s|%s\n' "$component" "$expire"
  done
}

segment_master_env() {
  if command -v systemd-detect-virt >/dev/null 2>&1; then
    systemd-detect-virt 2>/dev/null || printf 'physical'
  elif grep -q hypervisor /proc/cpuinfo 2>/dev/null; then
    printf 'kvm'
  else
    printf 'physical'
  fi
}

if [ "$ENTRY_MODE" = "master_ssh" ]; then
  _load_kubeconfig_auth || true
else
  _load_token_ref || true
fi

collect_segment api_readyz segment_api_readyz
collect_segment api_livez segment_api_livez
collect_segment api_version segment_api_version
collect_segment nodes segment_nodes
collect_segment leases segment_leases
collect_segment daemonsets segment_daemonsets
collect_segment pods segment_pods
collect_segment events segment_events
collect_segment configmaps segment_configmaps
collect_segment all_daemonsets segment_all_daemonsets

if [ "$ENTRY_MODE" = "master_ssh" ]; then
  collect_segment etcd_status segment_etcd_status
  collect_segment etcd_health segment_etcd_health
  collect_segment manifests segment_manifests
  collect_segment certificates segment_certificates
  collect_segment master_env segment_master_env
fi
