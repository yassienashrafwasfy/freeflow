#!/usr/bin/env bash
# End-to-end smoke test of the real stack: build, start, exercise the API with curl, tear down.
# Usage: scripts/stack-smoke.sh [--keep] [-h|--help]
#   --keep   leave the stack running afterwards (default: always tear down, deleting its volumes)
# Flow: healthz, register, login, create project, create class, upload a generated PNG, annotate,
# list images, then the object-storage path through the real MinIO: CORS preflight, presigned PUT
# (and a refused tampered PUT), complete, duplicate detection, background thumbnail (made by the
# in-process worker of the app), presigned download of the original and the thumbnail, export
# (coco, yolo, voc), a YOLO zip import (split folders seed the splits, re-import is deduplicated),
# then splits and a dataset version: assign a split, create the version (202),
# wait for the separate worker service to build it (resize + augmentation), read it back, export it
# (coco, yolo, voc), delete it.
# Uses its own compose project ($FREEFLOW_SMOKE_PROJECT, default "freeflow-smoke") with fresh
# volumes so it never touches the data of the regular "freeflow" stack. Ports 127.0.0.1:8000 and
# 127.0.0.1:9000 must be free. Secrets come from .env and are never printed.
set -euo pipefail
# shellcheck source=scripts/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
if wants_help "$@"; then print_help "${BASH_SOURCE[0]}"; exit 0; fi
keep=0
for a in "$@"; do
  case "$a" in
    --keep) keep=1 ;;
    *) die "unknown option: $a (see --help)" ;;
  esac
done
need docker curl python3
[[ -f "$ROOT/.env" ]] || die ".env is missing: run scripts/setup.sh first"

export FREEFLOW_STACK_PROJECT="${FREEFLOW_SMOKE_PROJECT:-freeflow-smoke}"
base="http://127.0.0.1:8000"
if curl -fsS --max-time 2 "$base/healthz" >/dev/null 2>&1; then
  die "something already answers on $base (stop it first, e.g. scripts/stack-down.sh)"
fi
if curl -sS --max-time 2 -o /dev/null "http://127.0.0.1:9000/" 2>/dev/null; then
  die "something already answers on 127.0.0.1:9000 (object storage port; stop it first)"
fi

work="$(mktemp -d)"
cleanup() {
  local rc=$?
  rm -rf "$work"
  if ((keep)) && ((rc == 0)); then
    info "stack left running (project $FREEFLOW_STACK_PROJECT)"
  else
    "$ROOT/scripts/stack-down.sh" --volumes >/dev/null 2>&1 || true
    info "stack torn down"
  fi
  exit "$rc"
}
trap cleanup EXIT

"$ROOT/scripts/stack-up.sh" >/dev/null

# jget <json> <python expression on d>
jget() { python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(eval(sys.argv[2]))' "$1" "$2"; }
# api <expected status> <method> <path> [curl args...]; body goes to $work/out, echoes the body
api() {
  local want="$1" method="$2" path="$3"; shift 3
  local code
  code="$(curl -sS -o "$work/out" -w '%{http_code}' -X "$method" "$base$path" "$@")"
  [[ "$code" == "$want" ]] || die "$method $path -> HTTP $code (expected $want): $(head -c 300 "$work/out")"
  cat "$work/out"
}
ok() { printf '    ok  %s\n' "$*"; }

step "smoke flow against $base"
body="$(api 200 GET /healthz)"; [[ "$(jget "$body" 'd["status"]')" == ok ]] || die "healthz body: $body"
ok "healthz"

email="smoke-$(python3 -c 'import secrets; print(secrets.token_hex(6))')@example.com"
password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
creds="$(python3 -c 'import json,sys; print(json.dumps({"email": sys.argv[1], "password": sys.argv[2]}))' "$email" "$password")"
json=(-H 'Content-Type: application/json')

api 201 POST /api/auth/register "${json[@]}" -d "$creds" >/dev/null
ok "register"
body="$(api 200 POST /api/auth/login "${json[@]}" -d "$creds")"
auth=(-H "Authorization: Bearer $(jget "$body" 'd["access_token"]')")
ok "login"
api 200 GET /api/auth/me "${auth[@]}" >/dev/null
ok "me"

body="$(api 201 POST /api/projects "${json[@]}" "${auth[@]}" -d '{"name":"smoke"}')"
pid="$(jget "$body" 'd["id"]')"
ok "create project $pid"
body="$(api 201 POST "/api/projects/$pid/classes" "${json[@]}" "${auth[@]}" -d '{"name":"thing"}')"
cid="$(jget "$body" 'd["id"]')"
ok "create class $cid"

# png <path> <width> <height> <blue>: a small gradient PNG, different bytes per <blue>
png() {
  python3 - "$@" <<'PY'
import struct, sys, zlib

def chunk(tag: bytes, data: bytes) -> bytes:
    body = tag + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

path, w, h, blue = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
rows = b"".join(
    b"\x00" + b"".join(bytes([(x * 4) % 256, (y * 5) % 256, blue]) for x in range(w)) for y in range(h)
)
png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
png += chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
open(path, "wb").write(png)
PY
}
png "$work/img.png" 64 48 128
body="$(api 201 POST "/api/projects/$pid/images" "${auth[@]}" -F "files=@$work/img.png;type=image/png")"
iid="$(jget "$body" 'd[0]["id"]')"
[[ "$(jget "$body" 'd[0]["width"]')" == 64 ]] || die "unexpected image size: $body"
ok "upload image $iid (64x48)"

anns="[{\"class_id\": $cid, \"x\": 5, \"y\": 6, \"w\": 20, \"h\": 10}]"
body="$(api 200 PUT "/api/images/$iid/annotations" "${json[@]}" "${auth[@]}" -d "$anns")"
[[ "$(jget "$body" 'len(d)')" == 1 ]] || die "annotation not stored: $body"
ok "annotate"
body="$(api 200 GET "/api/projects/$pid/images" "${auth[@]}")"
[[ "$(jget "$body" 'd[0]["annotation_count"]')" == 1 ]] || die "annotation_count wrong: $body"
ok "list images (annotation_count=1)"

# ---- object storage: presigned upload, complete, thumbnail, presigned download ----
step "object storage flow (MinIO on 127.0.0.1:9000)"
png "$work/big.png" 640 480 30
size="$(stat -c %s "$work/big.png")"
spec="$(python3 -c 'import json,sys; print(json.dumps({"files":[{"filename":"big.png","content_type":"image/png","size":int(sys.argv[1])}]}))' "$size")"
body="$(api 201 POST "/api/projects/$pid/uploads" "${json[@]}" "${auth[@]}" -d "$spec")"
put_url="$(jget "$body" 'd["uploads"][0]["url"]')"
upload_id="$(jget "$body" 'd["uploads"][0]["upload_id"]')"
[[ "$put_url" == http://127.0.0.1:9000/* ]] || die "presigned URL is not on the public endpoint: ${put_url%%\?*}"
ok "presign (URL host is the public endpoint)"

# CORS preflight: the browser asks storage whether the app's origin may PUT
hdr="$(curl -sS -D - -o /dev/null -X OPTIONS "$put_url" -H "Origin: $base" \
  -H 'Access-Control-Request-Method: PUT' -H 'Access-Control-Request-Headers: content-type' | tr -d '\r')"
grep -qi "^HTTP/[0-9.]* 2" <<<"$hdr" || die "preflight not answered with 2xx: $(head -n1 <<<"$hdr")"
grep -qi "^access-control-allow-origin: $base$" <<<"$hdr" || die "preflight does not allow origin $base"
grep -qi '^access-control-allow-methods:.*PUT' <<<"$hdr" || die "preflight does not allow PUT"
ok "CORS preflight allows $base to PUT"
hdr="$(curl -sS -D - -o /dev/null -X OPTIONS "$put_url" -H 'Origin: http://evil.example' \
  -H 'Access-Control-Request-Method: PUT' | tr -d '\r')"
if grep -qi '^access-control-allow-origin: \(\*\|http://evil.example\)' <<<"$hdr"; then
  die "preflight allows a foreign origin"
fi
ok "CORS preflight refuses a foreign origin"

# storage enforces what was announced: one extra byte, or another type, is refused
{ cat "$work/big.png"; printf 'x'; } >"$work/big-plus.png"
code="$(curl -sS -o /dev/null -w '%{http_code}' -X PUT "$put_url" -H 'Content-Type: image/png' --data-binary "@$work/big-plus.png")"
[[ "$code" == 403 ]] || die "PUT with a wrong size answered HTTP $code (expected 403)"
code="$(curl -sS -o /dev/null -w '%{http_code}' -X PUT "$put_url" -H 'Content-Type: text/html' --data-binary "@$work/big.png")"
[[ "$code" == 403 ]] || die "PUT with a wrong type answered HTTP $code (expected 403)"
code="$(curl -sS -o /dev/null -w '%{http_code}' -X PUT "${put_url%%\?*}" -H 'Content-Type: image/png' --data-binary "@$work/big.png")"
[[ "$code" == 403 ]] || die "unsigned PUT answered HTTP $code (expected 403)"
ok "tampered and unsigned PUTs are refused (403)"

# complete before the bytes arrived: pending, nothing created
cbody="{\"upload_ids\": [$upload_id]}"
body="$(api 200 POST "/api/projects/$pid/uploads/complete" "${json[@]}" "${auth[@]}" -d "$cbody")"
[[ "$(jget "$body" 'd["results"][0]["status"]')" == pending ]] || die "expected pending: $body"
ok "complete before the PUT is pending"

code="$(curl -sS -o /dev/null -w '%{http_code}' -X PUT "$put_url" -H 'Content-Type: image/png' --data-binary "@$work/big.png")"
[[ "$code" == 200 ]] || die "presigned PUT answered HTTP $code (expected 200)"
ok "presigned PUT of $size bytes"
body="$(api 200 POST "/api/projects/$pid/uploads/complete" "${json[@]}" "${auth[@]}" -d "$cbody")"
[[ "$(jget "$body" 'd["results"][0]["status"]')" == ready ]] || die "expected ready: $body"
[[ "$(jget "$body" 'd["results"][0]["image"]["width"]')" == 640 ]] || die "wrong dimensions: $body"
big_id="$(jget "$body" 'd["results"][0]["image"]["id"]')"
ok "complete -> image $big_id (640x480)"
body="$(api 200 POST "/api/projects/$pid/uploads/complete" "${json[@]}" "${auth[@]}" -d "$cbody")"
[[ "$(jget "$body" 'd["results"][0]["image"]["id"]')" == "$big_id" ]] || die "retry created another image: $body"
ok "complete is idempotent"

# the same bytes again are reported as a duplicate and no second image appears
body="$(api 201 POST "/api/projects/$pid/uploads" "${json[@]}" "${auth[@]}" -d "$spec")"
dup_url="$(jget "$body" 'd["uploads"][0]["url"]')"
dup_id="$(jget "$body" 'd["uploads"][0]["upload_id"]')"
curl -fsS -o /dev/null -X PUT "$dup_url" -H 'Content-Type: image/png' --data-binary "@$work/big.png"
body="$(api 200 POST "/api/projects/$pid/uploads/complete" "${json[@]}" "${auth[@]}" -d "{\"upload_ids\": [$dup_id]}")"
[[ "$(jget "$body" 'd["results"][0]["status"]')" == duplicate ]] || die "expected duplicate: $body"
[[ "$(jget "$body" 'd["results"][0]["duplicate_of"]')" == "$big_id" ]] || die "wrong duplicate_of: $body"
ok "same bytes again -> duplicate of $big_id"

# the in-process worker makes the thumbnail shortly after
thumb=""
for _ in $(seq 1 30); do
  body="$(api 200 GET "/api/projects/$pid/images" "${auth[@]}")"
  thumb="$(jget "$body" '[i["thumbnail_url"] for i in d if i["id"] == '"$big_id"'][0] or ""')"
  [[ -n "$thumb" ]] && break
  sleep 1
done
[[ -n "$thumb" ]] || die "no thumbnail after 30 s: $body"
curl -fsS -D "$work/thumb.hdr" -o "$work/thumb.webp" "$thumb" || die "thumbnail download failed"
grep -qi '^content-type: image/webp' "$work/thumb.hdr" || die "thumbnail is not image/webp"
[[ "$(head -c 4 "$work/thumb.webp")" == RIFF && "$(tail -c +9 "$work/thumb.webp" | head -c 4)" == WEBP ]] \
  || die "thumbnail is not a WebP file"
(( $(stat -c %s "$work/thumb.webp") < size )) || die "thumbnail is not smaller than the original"
ok "thumbnail ready, presigned GET returns a WebP ($(stat -c %s "$work/thumb.webp") bytes)"

# presigned download of the original is byte-identical; it is not served without a signature
body="$(api 200 GET "/api/images/$big_id/url" "${auth[@]}")"
orig="$(jget "$body" 'd["url"]')"
curl -fsS -o "$work/back.png" "$orig" || die "original download failed"
cmp -s "$work/big.png" "$work/back.png" || die "downloaded original differs from the upload"
code="$(curl -sS -o /dev/null -w '%{http_code}' "${orig%%\?*}")"
[[ "$code" == 403 ]] || die "unsigned GET answered HTTP $code (expected 403)"
ok "presigned GET returns the original bytes; unsigned GET is refused"

# another user cannot get URLs for this image
creds2="$(python3 -c 'import json,sys; print(json.dumps({"email": "other-" + sys.argv[1], "password": sys.argv[2]}))' "$email" "$password")"
api 201 POST /api/auth/register "${json[@]}" -d "$creds2" >/dev/null
body="$(api 200 POST /api/auth/login "${json[@]}" -d "$creds2")"
api 404 GET "/api/images/$big_id/url" -H "Authorization: Bearer $(jget "$body" 'd["access_token"]')" >/dev/null
ok "another user gets 404 for the image URL"

for fmt in coco yolo voc; do
  api 200 GET "/api/projects/$pid/export?format=$fmt" "${auth[@]}" >"$work/$fmt.zip"
  python3 -c 'import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert z.namelist(), "empty zip"' "$work/$fmt.zip" \
    || die "export $fmt is not a valid zip"
  ok "export $fmt"
done
# ---- zip import (YOLO with train/val folders, into a second project) ----
step "dataset import flow"
body="$(api 201 POST /api/projects "${json[@]}" "${auth[@]}" -d '{"name":"smoke-import"}')"
pid2="$(jget "$body" 'd["id"]')"
png "$work/imp-a.png" 40 30 10
png "$work/imp-b.png" 40 30 200
python3 - "$work" <<'PY'
import sys, zipfile

w = sys.argv[1]
with zipfile.ZipFile(f"{w}/yolo.zip", "w") as z:
    z.writestr("classes.txt", "thing\n")
    for split, name in (("train", "imp-a"), ("val", "imp-b")):
        z.write(f"{w}/{name}.png", f"images/{split}/{name}.png")
        z.writestr(f"labels/{split}/{name}.txt", "0 0.5 0.5 0.4 0.4\n")
PY
body="$(api 201 POST "/api/projects/$pid2/import?format=yolo" "${auth[@]}" -F "file=@$work/yolo.zip;type=application/zip")"
[[ "$(jget "$body" 'd["images_imported"]')" == 2 && "$(jget "$body" 'd["annotations_imported"]')" == 2 ]] \
  || die "unexpected import result: $body"
ok "import yolo zip (2 images, 2 boxes)"
body="$(api 200 GET "/api/projects/$pid2/splits" "${auth[@]}")"
[[ "$(jget "$body" 'd["train"]')" == 1 && "$(jget "$body" 'd["val"]')" == 1 ]] || die "import did not seed the splits: $body"
ok "import seeded the splits from the folders (train 1, val 1)"
body="$(api 201 POST "/api/projects/$pid2/import?format=yolo" "${auth[@]}" -F "file=@$work/yolo.zip;type=application/zip")"
[[ "$(jget "$body" 'len(d["duplicates"])')" == 2 ]] || die "re-import did not report duplicates: $body"
ok "re-import skips both images as duplicates"

# ---- dataset versions: splits, then a version built by the worker service ----
step "dataset version flow (worker service)"
api 200 PUT "/api/images/$iid/split" "${json[@]}" "${auth[@]}" -d '{"split":"train"}' >/dev/null
body="$(api 200 GET "/api/projects/$pid/splits" "${auth[@]}")"
[[ "$(jget "$body" 'd["train"]')" == 1 ]] || die "split counts wrong: $body"
ok "assign split train to image $iid"
cfg='{"name":"smoke","splits":{"train":1,"val":0,"test":0,"seed":1},"preprocessing":{"resize":{"mode":"fit_pad","width":32,"height":32}},"augmentation":{"copies_per_image":1,"steps":[{"type":"brightness","limit":0.3,"probability":1}]}}'
body="$(api 202 POST "/api/projects/$pid/versions" "${json[@]}" "${auth[@]}" -d "$cfg")"
vid="$(jget "$body" 'd["id"]')"
[[ "$(jget "$body" 'd["status"]')" == pending ]] || die "new version is not pending: $body"
ok "create version $vid (202, pending)"
status=pending
for _ in $(seq 1 60); do
  body="$(api 200 GET "/api/versions/$vid" "${auth[@]}")"
  status="$(jget "$body" 'd["status"]')"
  [[ "$status" == ready || "$status" == failed ]] && break
  sleep 2
done
[[ "$status" == ready ]] || die "version $vid is $status (see: docker compose logs worker): $body"
ok "worker built version $vid ($(jget "$body" 'd["stats"]["images"]') images)"
api 200 GET "/api/versions/$vid/images" "${auth[@]}" >/dev/null
for fmt in coco yolo voc; do
  api 200 GET "/api/versions/$vid/export?format=$fmt" "${auth[@]}" >"$work/v-$fmt.zip"
  python3 -c 'import sys,zipfile; n=zipfile.ZipFile(sys.argv[1]).namelist(); assert any(x.startswith("train/") for x in n), n' "$work/v-$fmt.zip" \
    || die "version export $fmt has no train/ folder"
  ok "export version $fmt"
done
api 204 DELETE "/api/versions/$vid" "${auth[@]}" >/dev/null
ok "delete version"
step "smoke test passed"
