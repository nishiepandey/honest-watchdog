#!/usr/bin/env bash
# Synthesize narration SSML with Amazon Polly (Honest Watchdog).
# Never handles credentials: needs an existing AWS session for $AWS_PROFILE (e.g. `aws sso login`).
#   bash film/tools/polly.sh                       # dry run: print the exact commands
#   bash film/tools/polly.sh --go [--voice ruth] [--line R1]
# In:  film/narration/ssml/<voice>/<id>.ssml + voice.json   (film/tools/make_ssml.py)
# Out: film/narration/out/<voice>/<id>.mp3 (Polly mp3, 24 kHz) + manifest.json (voice/engine/region/duration/ssml)
set -euo pipefail
PROFILE="${AWS_PROFILE:-default}"; REGION="${AWS_REGION:-us-east-1}"
FILM="$(cd "$(dirname "$0")/.." && pwd)"
GO=0; ONLY_VOICE=""; ONLY_LINE=""
while [[ $# -gt 0 ]]; do case "$1" in --go) GO=1;; --voice) ONLY_VOICE="$2"; shift;; --line) ONLY_LINE="$2"; shift;; *) echo "unknown $1" >&2; exit 2;; esac; shift; done
if [[ $GO -eq 1 ]] && ! aws sts get-caller-identity --profile "$PROFILE" --region "$REGION" >/dev/null 2>&1; then
  echo "NOT READY: no valid AWS session for '$PROFILE'. Owner action: aws login --profile $PROFILE" >&2; exit 3
fi
shopt -s nullglob
for vdir in "$FILM"/narration/ssml/*/; do
  key="$(basename "$vdir")"; [[ -n "$ONLY_VOICE" && "$key" != "$ONLY_VOICE" ]] && continue
  voice=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['VoiceId'])" "$vdir/voice.json")
  engine=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['Engine'])" "$vdir/voice.json")
  out="$FILM/narration/out/$key"; mkdir -p "$out"; echo "== $key VoiceId=$voice Engine=$engine Region=$REGION"
  new="["
  for ssml in "$vdir"/*.ssml; do
    id="$(basename "$ssml" .ssml)"; [[ -n "$ONLY_LINE" && "$id" != "$ONLY_LINE" ]] && continue
    if grep -q '{[A-Z0-9_]*}' "$ssml"; then echo "   SKIP $id: unfilled $(grep -o '{[A-Z0-9_]*}' "$ssml" | tr '\n' ' ')"; continue; fi
    cmd=(aws polly synthesize-speech --profile "$PROFILE" --region "$REGION" --engine "$engine" --voice-id "$voice"
         --text-type ssml --text "file://$ssml" --output-format mp3 --sample-rate 24000 "$out/$id.mp3")
    if [[ $GO -eq 0 ]]; then printf '   %q ' "${cmd[@]}"; echo; continue; fi
    "${cmd[@]}" >/dev/null
    dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$out/$id.mp3")
    echo "   $id ${dur}s"
    new+="{\"id\":\"$id\",\"voice\":\"$voice\",\"engine\":\"$engine\",\"region\":\"$REGION\",\"format\":\"mp3 24000 Hz\",\"duration_s\":$dur,\"ssml\":\"narration/ssml/$key/$id.ssml\",\"sha256_ssml\":\"$(sha256sum "$ssml" | cut -c1-16)\"},"
  done
  if [[ $GO -eq 1 ]]; then
python3 - "$out/manifest.json" "${new%,}]" <<'PY'
import json, os, sys
path, new = sys.argv[1], json.loads(sys.argv[2])
old = json.load(open(path)) if os.path.exists(path) else []
by = {e["id"]: e for e in old}; by.update({e["id"]: e for e in new})
json.dump(sorted(by.values(), key=lambda e: e["id"]), open(path, "w"), indent=1)
PY
  fi
done
[[ $GO -eq 0 ]] && echo "(dry run; add --go)"
exit 0
